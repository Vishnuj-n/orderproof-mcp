# GitHub Issues

Use `gh` in this checkout. Verify `gh repo view --json nameWithOwner` returns `Vishnuj-n/orderproof-mcp` before writing.

- Read the ticket and its parent spec with `gh issue view <n> --json number,title,body,labels,comments`.
- List work with `gh issue list --state open`. Publish specs and tickets with `gh issue create`.
- Use native sub-issues and blocking dependencies. On older CLI versions use `gh api` with numeric database IDs for links.
- Start a ticket only when all blockers are closed. Check `gh api repos/{owner}/{repo}/issues/<n> --jq .issue_dependencies_summary.blocked_by` for zero.
- Update labels with `gh issue edit`. Post verification with `gh issue comment` before closing completed work with `gh issue close`.

**PRs as a request surface: no.**
