"""Entry point: keep the frozen runtime alive, and never fail invisibly."""

import os
import sys
import traceback


def _crash_file() -> str:
    """Where to record failures that happen before the normal logging exists."""
    try:
        base = (os.path.dirname(sys.executable) if getattr(sys, "frozen", False)
                else os.path.dirname(os.path.abspath(__file__)))
        return os.path.join(base, "crash.log")
    except Exception:
        return ""


def _log_crash(detail: str) -> str:
    """Write the traceback next to the exe; a frozen import error has no console."""
    path = _crash_file()
    if not path:
        return ""
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(detail + "\n")
    except OSError:
        return ""
    return path


def _make_windowed_streams_safe() -> None:
    """Give a console-less build real stdout/stderr.

    PyInstaller's windowed bootloader leaves `sys.stdout` and `sys.stderr` as None,
    and libraries that write to them during import then raise AttributeError.
    """
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def _report_startup_failure(exc: BaseException) -> None:
    """Leave a readable trace and a visible dialog when startup dies.

    A packaged windowed pet that fails before its window appears is otherwise
    undiagnosable: with no console there is nowhere for the exception to go.
    """
    detail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    path = ""
    try:
        from core.diagnostics import log_line, log_path

        path = log_path()
        log_line("启动失败:\n" + detail)
    except Exception:
        pass
    path = _log_crash(detail) or path
    if getattr(sys, "frozen", False):
        try:
            import ctypes

            last = detail.strip().splitlines()[-1] if detail.strip() else str(exc)
            ctypes.windll.user32.MessageBoxW(
                None,
                "桌宠启动失败，窗口无法显示。\n\n详细错误已写入：\n"
                + (path or "(日志写入失败)")
                + "\n\n"
                + last[:300],
                "待办桌宠",
                0x10,
            )
        except Exception:
            pass


def main() -> None:
    _make_windowed_streams_safe()
    # Imported after the streams are safe, so a windowed build cannot crash on a
    # library that writes to sys.stdout at import time.
    from core.runtime_guard import preload_frozen_runtime

    # Import the frozen runtime before the GUI: Windows temp cleaners can delete the
    # extracted files while the pet runs (see core/runtime_guard.py).
    preload_frozen_runtime()

    from app.main_window import run

    run()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        detail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        _log_crash("--- startup failure ---\n" + detail)
        _report_startup_failure(exc)
        if getattr(sys, "frozen", False):
            sys.exit(1)
        raise
