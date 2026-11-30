# SusPackage CLI (`suspip`)

Standalone CLI wrapper for `pip` that screens PyPI installs for **slopsquatting** (non-existent/hallucinated packages), **typosquatting** (edit distance to top 1,000 PyPI packages), and **malicious source code** before `pip` runs.

## Install

Always use `-e` (editable install) and keep the `suspackage-cli` folder in place so `suspip` can locate its bundled `params.yaml`, `models/`, and `data/` from any directory.

### Option A: Inside an existing project's `.venv` (Recommended)
Activate your project's virtual environment and install `suspackage-cli` by path—this makes `suspip` available while that `.venv` is active, and ensures `suspip install ...` installs packages into that `.venv`:
```powershell
# With your project's .venv activated:
pip install -e C:\path\to\suspackage-cli
```

### Option B: Dedicated `.venv`
```powershell
cd suspackage-cli
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .
```

### Option C: Global install (accessible everywhere)
Run `pip install -e` outside any virtual environment using your global Python so `suspip` is on your system `PATH` in every terminal:
```powershell
pip install -e C:\path\to\suspackage-cli
```
> **Note on global vs. venv:** `suspip` delegates to `python -m pip` using the Python interpreter it was installed with. If you work inside project-specific `.venv`s, install `suspackage-cli` inside each `.venv` (Option A) so packages land in the right environment.

## Usage
```powershell
suspip install requests
suspip install -r requirements.txt
suspip --dry-run install reqeusts
suspip --policy strict install flask==2.3.1
```

Flags:
- `--policy {lenient,balanced,strict}` (default: `balanced`)
- `--dry-run`: scan and print verdicts without running `pip`
- `--allow-warn`: proceed past warnings without prompting
- `--check-deps`: also check unconditional direct `requires_dist` dependencies
- `--workers N`: parallel worker threads for PyPI checks (default: `8`)
- `--model PATH`: path to model bundle (default: `models/suspackage_model.joblib`)
- `--params PATH`: path to params file (default: `params.yaml`)
- `--help`: show wrapper help

## Aliasing `pip` to `suspip` (Recommended for AI Agents)
AI coding agents default to running `pip install ...` unless instructed otherwise. Alias `pip` to `suspip` in your shell profile so `pip install` is intercepted automatically:

**PowerShell (`$PROFILE`):**
```powershell
Set-Alias -Name pip -Value suspip
Set-Alias -Name pip3 -Value suspip
```
To persist across sessions, add those lines to your profile (`notepad $PROFILE`).

**Bash / Zsh (`~/.bashrc` or `~/.zshrc`):**
```bash
alias pip="suspip"
alias pip3="suspip"
```

> **Note:** Shell aliases intercept `pip ...` and `pip3 ...`, not `python -m pip ...`. If your AI agent runs `python -m pip`, instruct it in your agent/system rules to use `pip` or `suspip` instead.

## Verdicts (`ALLOW`, `WARN`, `BLOCK`)

| Verdict | Exit / Behavior | What triggers it |
|---|---|---|
| **`ALLOW`** (Pass) | Proceeds to `pip` | • PyPI `sdist` scores below `warn` threshold and is not a typosquat<br>• Local project (`.`) whose `pyproject.toml` dependencies all pass<br>• Non-install commands (`pip list`, `pip freeze`, `pip show`, etc.) |
| **`WARN`** | Prompts `[y/N]` (or exits `2` if non-interactive / `--dry-run`, unless `--allow-warn`) | • Model risk score is `>= warn` and `< block`<br>• **Typosquat candidate:** 1–2 edits from a top-1,000 PyPI package (length ≥ 4), even if model score is low<br>• **Wheel-only** PyPI package (no `sdist`) or local `.whl` file<br>• **Direct URL / VCS** install (`git+...`, `https://...`)<br>• **Custom index** (`--index-url` / `--extra-index-url`) |
| **`BLOCK`** | Aborts immediately (exit `1`; `pip` never runs) | • **Slopsquatting candidate:** package name returns `404` on PyPI<br>• Model risk score is `>= block` |

### Policy Thresholds

| Policy | Warn at | Block at |
|---|---|---|
| `lenient` | `0.298` | `0.829` |
| `balanced` (default) | `0.174` | `0.667` |
| `strict` | `0.133` | `0.298` |


