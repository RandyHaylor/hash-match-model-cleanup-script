@echo off
REM Convenience launcher. Pass 2+ folder paths plus any options.
REM Example:
REM   run.bat C:\loras D:\loras E:\loras --dry-run
REM
REM NOTE: the interactive single-keypress UI uses POSIX termios and will
REM not work natively on Windows. Use WSL for the intended experience.
python "%~dp0dedupe_loras_interactive.py" %*
