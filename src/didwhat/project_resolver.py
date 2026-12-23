from __future__ import annotations

import os
import platform
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from didwhat.models import ProjectRule


_REMOTE_URL_RE = re.compile(
    r"(?:git@|https?://|ssh://)[^/:]+[:/](.+?)(?:\.git)?/?$",
    re.IGNORECASE,
)


def normalize_path_str(raw: str | None) -> str | None:
    if not raw:
        return None
    s = raw.strip().strip('"').strip("'")
    if not s:
        return None
    # Strip Windows extended path prefix
    if s.lower().startswith("\\\\?\\unc\\"):
        s = "\\\\" + s[8:]
    elif s.startswith("\\\\?\\"):
        s = s[4:]
    # Normalize slashes
    s = s.replace("\\", "/")
    # Trim trailing slash except root (e.g. "/" or "D:/")
    while len(s) > 1 and s.endswith("/") and not (len(s) == 3 and s[1] == ":"):
        s = s[:-1]
    return s


def _path_cmp_key(path_str: str) -> str:
    return path_str.lower() if platform.system() == "Windows" else path_str


def extract_repo_name_from_remote(remote_url: str | None) -> str | None:
    if not remote_url:
        return None
    m = _REMOTE_URL_RE.search(remote_url.strip())
    if not m:
        return None
    repo_path = m.group(1).strip("/")
    # Keep last segment as clean project name, or owner/repo if ambiguous
    parts = [p for p in repo_path.split("/") if p]
    if not parts:
        return None
    return parts[-1]


def normalize_repo_identity(remote: str | None) -> str | None:
    if not remote:
        return None
    raw = remote.strip()
    if "://" not in raw:
        match = re.fullmatch(r"(?:[^@/]+@)?([^/:]+):(.+)", raw)
        if not match:
            return None
        raw = f"ssh://{match[1]}/{match[2]}"
    parsed = urlsplit(raw)
    if not parsed.hostname or parsed.scheme not in {"http", "https", "ssh", "git"}:
        return None
    path = parsed.path.strip("/").removesuffix(".git")
    port = parsed.port
    suffix = f":{port}" if port and port not in {22, 80, 443, 9418} else ""
    return f"{parsed.hostname.lower()}{suffix}/{path}" if path else None


def _read_origin_url_from_git_config(git_config_path: Path) -> str | None:
    if not git_config_path.is_file():
        return None
    try:
        text = git_config_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None
    in_origin = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            in_origin = stripped.lower() == '[remote "origin"]'
            continue
        if in_origin and stripped.lower().startswith("url"):
            parts = stripped.split("=", 1)
            if len(parts) == 2:
                return parts[1].strip()
    return None


@lru_cache(maxsize=2048)
def inspect_git_root(cwd_str: str) -> tuple[str | None, str | None]:
    """Resolve (canonical_repo_root, repo_display_name) for a local path, including git worktrees.

    Crucially, if `cwd_str` is an Orca or git worktree (where `.git` is a file containing
    `gitdir: <main_repo>/.git/worktrees/<name>`), this follows `commondir` back to the
    main repository so all worktrees collapse into ONE unified project.
    """
    try:
        p = Path(cwd_str)
        if not p.exists():
            return None, None
        cur = p if p.is_dir() else p.parent
    except Exception:
        return None, None

    visited = 0
    while cur and visited < 12:
        visited += 1
        dot_git = cur / ".git"
        if dot_git.is_dir():
            origin = _read_origin_url_from_git_config(dot_git / "config")
            repo_name = extract_repo_name_from_remote(origin) or cur.name
            return normalize_path_str(str(cur)), repo_name
        if dot_git.is_file():
            try:
                content = dot_git.read_text(encoding="utf-8", errors="replace").strip()
                if content.lower().startswith("gitdir:"):
                    gitdir_raw = content.split(":", 1)[1].strip()
                    gitdir = Path(gitdir_raw)
                    if not gitdir.is_absolute():
                        gitdir = (cur / gitdir).resolve()
                    # Check commondir for worktrees -> points to main `.git` directory
                    commondir_file = gitdir / "commondir"
                    if commondir_file.is_file():
                        cd_raw = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
                        common_git = Path(cd_raw)
                        if not common_git.is_absolute():
                            common_git = (gitdir / common_git).resolve()
                    else:
                        common_git = gitdir
                    main_root = common_git.parent if common_git.name == ".git" else common_git
                    origin = _read_origin_url_from_git_config(common_git / "config")
                    repo_name = extract_repo_name_from_remote(origin) or main_root.name
                    return normalize_path_str(str(main_root)), repo_name
            except Exception:
                return normalize_path_str(str(cur)), cur.name

        parent = cur.parent
        if parent == cur:
            break
        cur = parent

    return None, None


def _heuristic_project_from_path(norm_cwd: str | None) -> tuple[str, str]:
    if not norm_cwd:
        return "unassigned", "Unassigned"

    home_norm = normalize_path_str(str(Path.home()))
    if home_norm and _path_cmp_key(norm_cwd) == _path_cmp_key(home_norm):
        return "general", "General / Home"

    parts = [p for p in norm_cwd.split("/") if p and not p.endswith(":")]
    if not parts:
        return "general", "General / Root"

    # Handle Orca worktree naming fallback when worktree folder was already deleted:
    # e.g. .../orca-workspace/<RepoName>/<branch-or-worktree> or .../orca-workspace/<RepoName>-<suffix>
    lower_parts = [p.lower() for p in parts]
    for marker in ("orca-workspace", "worktrees", ".worktrees"):
        if marker in lower_parts:
            idx = lower_parts.index(marker)
            if idx + 1 < len(parts):
                cand = parts[idx + 1]
                # If structure is orca-workspace/<project>-<worktree> with no nested folder
                if idx + 2 == len(parts) and "-" in cand:
                    head = cand.split("-", 1)[0]
                    if len(head) >= 2:
                        return f"proj:{head.lower()}", head
                return f"proj:{cand.lower()}", cand

    # Ignore generic container names if nested
    leaf = parts[-1]
    if leaf.lower() in {"src", "app", "backend", "frontend", "web", "server", "client"} and len(parts) >= 2:
        leaf = parts[-2]
    return f"proj:{leaf.lower()}", leaf


class ProjectResolver:
    """Three-tier project resolver: user rules -> git/worktree root -> path heuristic."""

    def __init__(self, rules: list[ProjectRule] | None = None) -> None:
        # A sync/recompute gets a fresh filesystem view, including formerly missing repositories.
        inspect_git_root.cache_clear()
        self.rules = sorted(
            [r for r in (rules or []) if r.enabled],
            key=lambda r: (r.priority, r.id or 0),
        )

    def resolve(
        self,
        cwd: str | None,
        git_repo: str | None = None,
        title: str = "",
        first_user_prompt: str = "",
    ) -> tuple[str, str, str | None]:
        """Return (project_key, project_name, resolved_git_repo)."""
        norm_cwd = normalize_path_str(cwd)
        resolved_repo = git_repo

        # Enrich with live git/worktree detection if local path exists
        git_root_path: str | None = None
        git_repo_name: str | None = None
        if norm_cwd:
            git_root_path, git_repo_name = inspect_git_root(norm_cwd)
            if git_root_path:
                origin = _read_origin_url_from_git_config(Path(git_root_path) / ".git" / "config")
                if origin:
                    resolved_repo = origin
        if not git_repo_name and resolved_repo:
            git_repo_name = extract_repo_name_from_remote(resolved_repo) or resolved_repo

        # Tier 1: User-defined mapping rules
        cmp_cwd = _path_cmp_key(norm_cwd) if norm_cwd else ""
        cmp_git_root = _path_cmp_key(git_root_path) if git_root_path else ""
        haystack = f"{title}\n{first_user_prompt}".lower()

        for rule in self.rules:
            pat = rule.pattern.strip()
            if not pat:
                continue
            mt = rule.match_type
            matched = False
            if mt == "path_prefix":
                norm_pat = _path_cmp_key(normalize_path_str(pat) or pat)
                prefix = norm_pat if norm_pat.endswith("/") else norm_pat + "/"
                if (cmp_cwd and (cmp_cwd == norm_pat or cmp_cwd.startswith(prefix))) or (
                    cmp_git_root and (cmp_git_root == norm_pat or cmp_git_root.startswith(prefix))
                ):
                    matched = True
            elif mt == "repo":
                if git_repo_name and git_repo_name.lower() == pat.lower():
                    matched = True
                elif resolved_repo and pat.lower() in resolved_repo.lower():
                    matched = True
            elif mt == "keyword":
                if pat.lower() in haystack or (cmp_cwd and pat.lower() in cmp_cwd):
                    matched = True
            elif mt == "regex":
                try:
                    if re.search(pat, norm_cwd or "", re.IGNORECASE) or re.search(pat, haystack, re.IGNORECASE):
                        matched = True
                except re.error:
                    pass

            if matched:
                slug = re.sub(r"\s+", "-", rule.project_name.strip().lower())
                return f"rule:{slug}", rule.project_name.strip(), resolved_repo

        # Tier 2: Git repository / worktree main repo
        identity = normalize_repo_identity(resolved_repo)
        if identity:
            return f"git:{identity}", (git_repo_name or identity.rsplit("/", 1)[-1]).strip(), resolved_repo
        if git_root_path:
            return f"git-root:{_path_cmp_key(git_root_path)}", git_repo_name or Path(git_root_path).name, resolved_repo

        # Tier 3: Path heuristic
        pk, pn = _heuristic_project_from_path(norm_cwd)
        if norm_cwd and pk.startswith("proj:"):
            pk = f"path:{_path_cmp_key(norm_cwd)}"
        return pk, pn, resolved_repo
