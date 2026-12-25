<#
.SYNOPSIS
    Deploys OrderProof MCP to Azure Container Apps using:
    - Single Resource Group (rg-twiggy-genie) in centralindia
    - GitHub Container Registry (GHCR) image (no ACR cost)
    - Azure Files mount for data/twiggy_genie_v1 (keeps dataset out of image)
    - Scale-to-zero (minReplicas = 0) with 0.25 vCPU / 0.5 GiB RAM

.NOTES
    Do NOT run this script without explicit approval for Azure credit/cost usage.
    Delete the single resource group to stop all billing immediately:
        az group delete --name rg-twiggy-genie --yes --no-wait
#>
param(
    [string]$ResourceGroup = "rg-twiggy-genie",
    [string]$Location = "centralindia",
    [string]$EnvironmentName = "env-twiggy-genie",
    [string]$AppName = "orderproof-mcp",
    [string]$StorageAccountName = "sttwiggygenie$((Get-Random -Maximum 99999))",
    [string]$ShareName = "twiggy-data",
    [string]$Image = "ghcr.io/vishnuj-n/orderproof-mcp:latest",
    [string]$GhcrUsername = "",
    [string]$GhcrToken = "",
    [int]$MinReplicas = 0
)

$ErrorActionPreference = "Stop"

# Verify Azure CLI login and region availability
Write-Host "Checking Azure CLI login and Container Apps availability in '$Location'..."
$subscriptionId = az account show --query id -o tsv
if (-not $subscriptionId) {
    throw "Not logged in to Azure CLI. Run 'az login' first."
}

$locations = az provider show --namespace Microsoft.App --query "resourceTypes[?resourceType=='managedEnvironments'].locations[]" -o tsv
if ($locations -notcontains $Location -and $locations -notcontains "Central India") {
    Write-Warning "Location '$Location' was not found in Microsoft.App supported locations. Verify with: az provider show --namespace Microsoft.App"
}

# 1. Single resource group for clean teardown
Write-Host "1/6 Creating resource group '$ResourceGroup' in '$Location'..."
az group create --name $ResourceGroup --location $Location --output none

# 2. Storage Account + Azure Files share for organizer dataset (~974 KB, 6 files)
Write-Host "2/6 Creating storage account '$StorageAccountName' and share '$ShareName'..."
az storage account create `
    --name $StorageAccountName `
    --resource-group $ResourceGroup `
    --location $Location `
    --sku Standard_LRS `
    --kind StorageV2 `
    --allow-blob-public-access false `
    --output none

az storage share-rm create `
    --resource-group $ResourceGroup `
    --storage-account $StorageAccountName `
    --name $ShareName `
    --quota 1 `
    --enabled-protocols SMB `
    --output none

$storageKey = az storage account keys list `
    --resource-group $ResourceGroup `
    --account-name $StorageAccountName `
    --query "[0].value" -o tsv

# 3. Upload local dataset to Azure Files share
$datasetPath = Resolve-Path (Join-Path $PSScriptRoot "..\..\data\twiggy_genie_v1")
Write-Host "3/6 Uploading '$datasetPath' to Azure Files share '$ShareName'..."
az storage file upload-batch `
    --account-name $StorageAccountName `
    --account-key $storageKey `
    --destination $ShareName `
    --source $datasetPath `
    --output none

# 4. Container Apps Environment + link Azure Files share (read-only)
# Use ConsumptionOnly (not Express, which does not support AzureFile mounts).
Write-Host "4/6 Creating Container Apps environment '$EnvironmentName' (ConsumptionOnly)..."
az containerapp env create `
    --name $EnvironmentName `
    --resource-group $ResourceGroup `
    --location $Location `
    --environment-mode ConsumptionOnly `
    --output none

Write-Host "5/6 Linking Azure Files share '$ShareName' (ReadOnly)..."
az containerapp env storage set `
    --name $EnvironmentName `
    --resource-group $ResourceGroup `
    --storage-name $ShareName `
    --storage-type AzureFile `
    --azure-file-account-name $StorageAccountName `
    --azure-file-account-key $storageKey `
    --azure-file-share-name $ShareName `
    --access-mode ReadOnly `
    --output none

# 6. Render containerapp.yaml and create/update the Container App
$envId = az containerapp env show `
    --name $EnvironmentName `
    --resource-group $ResourceGroup `
    --query id -o tsv

$templatePath = Join-Path $PSScriptRoot "containerapp.yaml"
$renderedPath = Join-Path ([System.IO.Path]::GetTempPath()) "orderproof-containerapp-rendered.yaml"
$yaml = Get-Content -Raw -Path $templatePath
$yaml = $yaml.Replace("__MANAGED_ENVIRONMENT_ID__", $envId)
$yaml = $yaml.Replace("__IMAGE__", $Image)
$yaml = $yaml.Replace("__MIN_REPLICAS__", $MinReplicas.ToString())
Set-Content -Path $renderedPath -Value $yaml -Encoding utf8

Write-Host "6/6 Deploying Container App '$AppName' (0.25 vCPU, 0.5 GiB, minReplicas=$MinReplicas)..."
try {
    az containerapp show --name $AppName --resource-group $ResourceGroup --output none 2>$null
    $exists = $LASTEXITCODE -eq 0
} catch {
    $exists = $false
}

if ($exists) {
    az containerapp update --name $AppName --resource-group $ResourceGroup --yaml $renderedPath --output table
} else {
    az containerapp create --name $AppName --resource-group $ResourceGroup --yaml $renderedPath --output table
}

if ($GhcrUsername -and $GhcrToken) {
    Write-Host "Configuring private GHCR registry credentials..."
    az containerapp registry set `
        --name $AppName `
        --resource-group $ResourceGroup `
        --server ghcr.io `
        --username $GhcrUsername `
        --password $GhcrToken `
        --output none
}

Remove-Item -Path $renderedPath -Force -ErrorAction SilentlyContinue

$fqdn = az containerapp show --name $AppName --resource-group $ResourceGroup --query "properties.configuration.ingress.fqdn" -o tsv
Write-Host ""
Write-Host "Deployed! App URL: https://$fqdn"
Write-Host "Next steps:"
Write-Host "  1. Set runtime secrets (e.g. GEMINI_API_KEY / AZURE_OPENAI_* / SUPABASE_* / TWIGGY_DATABASE_URL):"
Write-Host "     az containerapp secret set --name $AppName --resource-group $ResourceGroup --secrets gemini-api-key=YOUR_KEY"
Write-Host "     az containerapp update --name $AppName --resource-group $ResourceGroup --set-env-vars GEMINI_API_KEY=secretref:gemini-api-key"
Write-Host "  2. Set a `$5 budget alert in Azure Cost Management -> Budgets for '$ResourceGroup'."
Write-Host "  3. Delete everything when done:"
Write-Host "     az group delete --name $ResourceGroup --yes --no-wait"
