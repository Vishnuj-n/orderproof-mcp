#!/usr/bin/env python3
"""List ALL_CAPS words (API_KEY, LLM_MODEL, ...) in a project, honoring .gitignore."""
import argparse
import os
import re
import subprocess
import sys
import tempfile
from collections import defaultdict

# Starts with a letter (optionally after underscores), no lowercase, 2+ characters.
CAPS = re.compile(r"(?<!\w)_*[A-Z][A-Z0-9_]+(?!\w)")

# Places where a name is clearly used as an environment variable.
NAME = r"([A-Z_][A-Z0-9_]*)"
ENV_USES = re.compile(
    r"""(?:getenv|setenv|delenv|environ(?:\.(?:get|pop|setdefault))?|\benv\.get)\s*[\(\[]\s*["']""" + NAME + r"""["']"""
    r"|(?:process\.env|import\.meta\.env)(?:\.|\[[\"'])" + NAME +
    r"|\$env:" + NAME
)
SHELL_VAR = re.compile(r"\$\{" + NAME + r"(?=[}:?\-])")
DOTENV_LINE = re.compile(r"^\s*(?:#\s*)?(?:export\s+)?" + NAME + r"\s*=")
DOCKER_LINE = re.compile(r"^\s*(?:(?:ENV|ARG)\s+" + NAME + r"|(?:(?:ENV|ARG)\s+)?" + NAME + r"=)")
YAML_LINE = re.compile(r"^\s*(?:-\s*name:\s*[\"']?" + NAME + r"[\"']?\s*$|(?:-\s*)?" + NAME + r"\s*[:=])")


def env_names(filename, line):
    """Return the environment variable names that this line reads or defines."""
    base = os.path.basename(filename).lower()
    patterns = [ENV_USES]
    if not base.endswith((".js", ".jsx", ".ts", ".tsx", ".md")):  # ${X} in JS is not env
        patterns.append(SHELL_VAR)
    if base.startswith(".env") or base.endswith(".env"):
        patterns.append(DOTENV_LINE)
    if base.startswith("dockerfile"):
        patterns.append(DOCKER_LINE)
    if base.endswith((".yml", ".yaml")):
        patterns.append(YAML_LINE)
    return {g for p in patterns for m in p.finditer(line) for g in m.groups() if g}


def git(args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True)


def list_files(root):
    """Tracked + untracked files, minus ignored ones. Works outside a repo too."""
    ls = ["ls-files", "-z", "--cached", "--others", "--exclude-standard"]
    if git(["rev-parse", "--is-inside-work-tree"], root).returncode == 0:
        result = git(ls, root)
    else:
        # Not a repo: use a throwaway one so .gitignore still applies.
        with tempfile.TemporaryDirectory() as tmp:
            git(["init", "-q", "--bare", tmp], root)
            result = git([f"--git-dir={tmp}", f"--work-tree={root}", *ls], root)
    if result.returncode != 0:
        sys.exit(result.stderr.decode(errors="replace"))
    return sorted({os.fsdecode(p) for p in result.stdout.split(b"\0") if p})


def scan(root, underscore_only, env_only=False):
    found = defaultdict(list)  # word -> ["file:line", ...]
    env = set()
    for name in list_files(root):
        path = os.path.join(root, name)
        if os.path.islink(path) or not os.path.isfile(path):
            continue
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as e:
            print(f"skipped {name}: {e}", file=sys.stderr)
            continue
        if b"\0" in data[:8192]:  # binary file
            continue
        for number, line in enumerate(data.decode("utf-8", "replace").split("\n"), 1):
            env |= env_names(name, line)
            for word in CAPS.findall(line):
                if underscore_only and "_" not in word.strip("_"):
                    continue
                location = f"{name}:{number}"
                if location not in found[word]:
                    found[word].append(location)
    if env_only:
        return {word: places for word, places in found.items() if word in env}
    return found


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", default=".", help="folder to scan")
    parser.add_argument("-u", "--underscore-only", action="store_true",
                        help="only words like API_KEY, not TODO or HTTP")
    parser.add_argument("-e", "--env", action="store_true",
                        help="only environment variables")
    parser.add_argument("-n", "--names-only", action="store_true",
                        help="print unique words without locations")
    args = parser.parse_args()
    if not os.path.isdir(args.path):
        parser.error(f"not a folder: {args.path}")

    found = scan(os.path.abspath(args.path), args.underscore_only, args.env)
    for word in sorted(found):
        print(word)
        if not args.names_only:
            for location in found[word]:
                print(f"    {location}")
    print(f"\n{len(found)} unique words", file=sys.stderr)


if __name__ == "__main__":
    main()