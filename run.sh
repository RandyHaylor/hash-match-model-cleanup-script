#!/usr/bin/env bash
# Convenience launcher. Pass 2+ folder paths plus any options.
# Example:
#   ./run.sh /drive_a/loras /drive_b/loras /drive_c/loras --dry-run
script_directory_absolute_path="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
python3 "${script_directory_absolute_path}/dedupe_loras_interactive.py" "$@"
