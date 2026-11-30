"""CLI interceptor for pip: statically screens PyPI installs before running pip."""
from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import pandas as pd

from .config import load_params
from .extract import featurize
from .features.name import NameFeatures, norm
from .model_bundle import POLICIES, ModelBundle
from .pip_parser import (
    InstallTarget,
    classify_target,
    extract_exact_version,
    parse_pip_args,
    parse_pyproject_deps,
)
from .pypi import download_sdist, fetch_package_info


@dataclass
class CheckResult:
    target: str
    action: str  # "allow" | "warn" | "block"
    score: float | None
    reason: str


def _split_sus_args(argv: Sequence[str]) -> tuple[argparse.Namespace, list[str]]:
    """Extract suspackage wrapper flags without interfering with pip's own flags."""
    ap = argparse.ArgumentParser(prog="suspip", add_help=False)
    ap.add_argument("--policy", choices=POLICIES, default="balanced")
    ap.add_argument("--model", default="models/suspackage_model.joblib")
    ap.add_argument("--params", default="params.yaml")
    ap.add_argument("--dry-run", action="store_true", help="Scan targets only; do not invoke pip")
    ap.add_argument("--allow-warn", action="store_true", help="Proceed on warnings without prompting")
    ap.add_argument("--check-deps", action="store_true", help="Also scan direct requires_dist from PyPI")
    ap.add_argument("--workers", type=int, default=8, help="Parallel worker threads for PyPI checks")
    ap.add_argument("--help", action="store_true", help="Show suspackage wrapper help")
    return ap.parse_known_args(list(argv))


_BUNDLE_ROOT = Path(__file__).resolve().parents[2]


def _resolve_asset(path_str: str) -> Path:
    p = Path(path_str)
    if p.exists():
        return p
    bundled = _BUNDLE_ROOT / path_str
    return bundled if bundled.exists() else p


def _load_runtime(params_path: str, model_path: str):
    resolved_params = _resolve_asset(params_path)
    resolved_model = _resolve_asset(model_path)
    params = load_params(str(resolved_params))
    pop_path = Path(params["paths"]["popular"])
    if not pop_path.is_absolute() and not pop_path.exists():
        pop_path = resolved_params.parent / pop_path
    pop_df = pd.read_csv(pop_path).sort_values("download_count", ascending=False)
    popular = pop_df["project"].map(norm).head(params["extract"]["popular_top_n"]).tolist()
    namer = NameFeatures(popular)
    bundle = ModelBundle.load(resolved_model)
    return params["extract"], namer, bundle


def _score_archive(name: str, archive_path: Path, cfg: dict, namer: NameFeatures,
                   bundle: ModelBundle, policy: str) -> CheckResult:
    try:
        features = featurize(name, archive_path, cfg, namer)
    except ValueError as e:
        return CheckResult(name, "warn", None, str(e))
    score = bundle.predict_proba(features)
    action = bundle.decide(score, policy)
    reason = f"risk={score:.3f} (policy={policy})"
    if features.get("is_typosquat"):
        near = features.get("x_nearest_popular", "")
        dist = features.get("name_edit_dist", "")
        reason += f"; typosquat candidate near '{near}' (edit_dist={dist})"
        if action == "allow":
            action = "warn"
    return CheckResult(name, action, score, reason)


def check_target(target: InstallTarget, cfg: dict, namer: NameFeatures, bundle: ModelBundle,
                 policy: str, check_deps: bool = False, seen: set[str] | None = None,
                 seen_lock: threading.Lock | None = None) -> list[CheckResult]:
    """Evaluate one InstallTarget and return one or more CheckResults."""
    if seen is None:
        seen = set()

    def _claim(key: str) -> bool:
        if seen_lock is None:
            if key in seen:
                return False
            seen.add(key)
            return True
        with seen_lock:
            if key in seen:
                return False
            seen.add(key)
            return True

    if target.kind == "vcs_or_url":
        return [CheckResult(target.raw, "warn", None, "direct URL/VCS install bypasses PyPI")]

    if target.kind == "local_archive":
        p = Path(target.raw)
        if p.suffix.lower() == ".whl":
            return [CheckResult(target.raw, "warn", None, "wheel archive cannot be inspected statically")]
        if not p.is_file():
            return [CheckResult(target.raw, "warn", None, "local archive not found on disk")]
        return [_score_archive(p.stem, p, cfg, namer, bundle, policy)]

    if target.kind == "local_project":
        p = Path(target.raw)
        deps = parse_pyproject_deps(p)
        if not deps:
            return [CheckResult(target.raw, "allow", None, "local project (no pyproject.toml dependencies found)")]
        results: list[CheckResult] = []
        for dep in deps:
            results.extend(check_target(dep, cfg, namer, bundle, policy,
                                        check_deps=False, seen=seen, seen_lock=seen_lock))
        return results

    # PyPI package
    name = target.name or target.raw
    exact_ver = extract_exact_version(target.specifier)
    claim_key = f"{name}=={exact_ver}" if exact_ver else name
    if not _claim(claim_key):
        return []

    label = claim_key
    release = fetch_package_info(name, version=exact_ver)
    if release is None:
        return [CheckResult(label, "block", 1.0, "slopsquatting candidate: package not found on PyPI (404)")]

    name_info = namer(name)
    typo_note = ""
    if name_info["is_typosquat"]:
        typo_note = f"typosquat candidate near '{name_info['x_nearest_popular']}' (edit_dist={name_info['name_edit_dist']})"

    if not release.sdist_url:
        reason = "wheel-only package: cannot inspect source statically"
        if typo_note:
            reason = f"{typo_note}; {reason}"
        return [CheckResult(label, "warn", None, reason)]

    with tempfile.TemporaryDirectory(prefix="suspkg_") as tmp:
        archive_path = download_sdist(release.sdist_url, Path(tmp), release.sdist_filename)
        res = _score_archive(name, archive_path, cfg, namer, bundle, policy)
        res.target = label

    results = [res]
    if check_deps and release.requires_dist:
        for dep_spec in release.requires_dist:
            if ";" in dep_spec and "extra ==" in dep_spec.split(";", 1)[1]:
                continue
            dep_target = classify_target(dep_spec, source=f"requires_dist:{name}")
            if dep_target.kind == "pypi" and dep_target.name:
                results.extend(check_target(dep_target, cfg, namer, bundle, policy,
                                            check_deps=False, seen=seen, seen_lock=seen_lock))
    return results


def _print_report(results: list[CheckResult]) -> None:
    for r in results:
        tag = r.action.upper().ljust(5)
        score_str = f"{r.score:.3f}" if r.score is not None else "  -  "
        print(f"[suspip] {tag} | score={score_str} | {r.target} | {r.reason}", file=sys.stderr)


def _print_aborted(flagged: list[CheckResult]) -> None:
    names = ", ".join(r.target for r in flagged)
    print(f"[suspip] Aborted packages ({len(flagged)}): {names}", file=sys.stderr)


def _confirm_warnings() -> bool:
    if not sys.stdin.isatty():
        return False
    try:
        ans = input("[suspip] Warnings detected. Continue with pip install? [y/N]: ").strip().lower()
    except EOFError:
        return False
    return ans in ("y", "yes")


def main(argv: Sequence[str] | None = None) -> int:
    sus_args, pip_argv = _split_sus_args(sys.argv[1:] if argv is None else argv)
    if sus_args.help:
        print("Usage: suspip [--policy {lenient,balanced,strict}] [--dry-run] "
              "[--allow-warn] [--check-deps] [--workers N] [--model PATH] [--params PATH] [--help] <pip args...>")
        return 0

    parsed = parse_pip_args(pip_argv)
    if not parsed.is_install or not parsed.targets:
        if sus_args.dry_run:
            print("[suspip] Dry-run: no install targets to scan.", file=sys.stderr)
            return 0
        return subprocess.call([sys.executable, "-m", "pip", *parsed.pip_args])

    cfg, namer, bundle = _load_runtime(sus_args.params, sus_args.model)
    results: list[CheckResult] = []
    if parsed.has_custom_index:
        results.append(CheckResult("<index>", "warn", None, "custom --index-url / --extra-index-url specified"))

    seen: set[str] = set()
    seen_lock = threading.Lock()
    workers = max(1, min(sus_args.workers, len(parsed.targets)))
    if workers == 1:
        for target in parsed.targets:
            results.extend(check_target(target, cfg, namer, bundle, sus_args.policy,
                                        check_deps=sus_args.check_deps, seen=seen, seen_lock=seen_lock))
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [
                pool.submit(check_target, target, cfg, namer, bundle, sus_args.policy,
                            sus_args.check_deps, seen, seen_lock)
                for target in parsed.targets
            ]
            for fut in futures:
                results.extend(fut.result())

    _print_report(results)

    blocked = [r for r in results if r.action == "block"]
    if blocked:
        print("[suspip] Blocked: one or more packages failed security policy.", file=sys.stderr)
        _print_aborted(blocked)
        return 1

    warned = [r for r in results if r.action == "warn"]
    if warned and not sus_args.allow_warn:
        if sus_args.dry_run or not _confirm_warnings():
            print("[suspip] Aborted due to warnings (pass --allow-warn to override).", file=sys.stderr)
            _print_aborted(warned)
            return 2

    if sus_args.dry_run:
        print("[suspip] Dry-run complete: all checks passed.", file=sys.stderr)
        return 0

    return subprocess.call([sys.executable, "-m", "pip", *parsed.pip_args])


if __name__ == "__main__":
    raise SystemExit(main())
