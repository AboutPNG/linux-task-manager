# Contributing to Task Manager for Linux

Contributions are welcome! Whether it is a bug fix, better support for another Linux desktop environment or distribution, GPU vendor support, or a new theme, please follow these guidelines.

## Getting Started

1. Fork and clone the repository.
2. Create a Python virtual environment or install dependencies:
   ```bash
   python3 -m venv .venv
   .venv/bin/pip install -r requirements.txt
   ```
3. Run the app locally:
   ```bash
   .venv/bin/python3 task_manager.py
   ```

## Architecture & Conventions

- Read [DEVELOPING.md](DEVELOPING.md) for the module layout, page contract, and GUI thread rules.
- Read [tm/themes/THEMES.md](tm/themes/THEMES.md) before adding or modifying themes.
- Never block the Qt GUI thread on subprocesses — always use `tm.common.run_task(...)`.
- Keep all process actions routed through `tm/actions.py` so safety confirmations and `pkexec` elevation stay consistent.
- All bundled theme artwork must be original and compatible with the MIT license.

## Before Opening a Pull Request

Run the built-in checks and offscreen smoke test:

```bash
python3 task_manager.py --check
QT_QPA_PLATFORM=offscreen python3 tests/smoke_test.py
bash -n install.sh
```
