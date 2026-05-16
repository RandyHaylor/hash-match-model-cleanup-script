#!/usr/bin/env python3
"""
Interactively find and resolve duplicate model/lora files across multiple folders.

Usage:
    python3 dedupe_loras_interactive.py PATH1 PATH2 PATH3 [--dry-run]

Groups files whose "normalized stem" matches. Normalization:
    1. Drop file extension.
    2. Truncate at first occurrence of any character in --break-chars (default: [( ).
    3. Strip trailing whitespace and lowercase.

For each normalized stem that appears under 2+ distinct parent directories
(across or within the supplied roots), shows a numbered list of those
directories with the matching filenames in each. Press:
    1..9  -> KEEP files in that listing, DELETE files in all other listings for this group
    SPACE -> skip this group
    q     -> quit
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
import select
import termios
import tty
from collections import defaultdict
from pathlib import Path


DEFAULT_TARGET_EXTENSIONS_REQUIRING_HASH_MATCH = 'safetensors'
DEFAULT_HASH_ALGORITHM_NAME = 'blake2b'
HASH_READ_CHUNK_SIZE_BYTES = 4 * 1024 * 1024


NUMPAD_APPLICATION_MODE_FINAL_BYTE_TO_DIGIT_CHARACTER = {
    'p': '0', 'q': '1', 'r': '2', 's': '3', 't': '4',
    'u': '5', 'v': '6', 'w': '7', 'x': '8', 'y': '9',
}


DEFAULT_SEPARATOR_CHARACTERS_FOR_STEM_TRUNCATION = '[('


def compute_normalized_stem_key(filename_without_directory: str, separator_characters: str) -> str:
    stem_without_extension = Path(filename_without_directory).stem
    earliest_separator_index = len(stem_without_extension)
    for separator_character in separator_characters:
        found_index = stem_without_extension.find(separator_character)
        if found_index != -1 and found_index < earliest_separator_index:
            earliest_separator_index = found_index
    truncated_stem = stem_without_extension[:earliest_separator_index]
    return truncated_stem.rstrip().lower()


def collect_files_grouped_by_normalized_stem(root_paths: list[Path], separator_characters: str) -> dict[str, list[Path]]:
    grouped_files_by_stem_key: dict[str, list[Path]] = defaultdict(list)
    for root_path in root_paths:
        if not root_path.exists():
            print(f"WARNING: path does not exist, skipping: {root_path}", file=sys.stderr)
            continue
        for current_directory, _subdirs, filenames_in_current_directory in os.walk(root_path):
            for filename in filenames_in_current_directory:
                stem_key = compute_normalized_stem_key(filename, separator_characters)
                if not stem_key:
                    continue
                grouped_files_by_stem_key[stem_key].append(Path(current_directory) / filename)
    return grouped_files_by_stem_key


def compute_file_content_hash_digest(file_path: Path, hash_algorithm_name: str) -> str:
    hasher = hashlib.new(hash_algorithm_name)
    with open(file_path, 'rb') as binary_file_handle:
        while True:
            chunk_bytes = binary_file_handle.read(HASH_READ_CHUNK_SIZE_BYTES)
            if not chunk_bytes:
                break
            hasher.update(chunk_bytes)
    return hasher.hexdigest()


def partition_candidate_group_into_hash_matched_subgroups(
    files_grouped_by_parent_directory: dict[Path, list[Path]],
    target_extensions_set: set[str],
    hash_algorithm_name: str,
    hash_digest_cache_by_path: dict[Path, str],
) -> list[dict[Path, list[Path]]]:
    """
    Partitions listings within a candidate group by the content hash of their
    target-extension file(s). Each returned subgroup contains 2+ listings that share
    the same hash. Listings with zero target-extension files, or with multiple
    target-ext files that don't agree internally, are excluded from all subgroups.
    """
    listings_indexed_by_their_target_hash_digest: dict[str, dict[Path, list[Path]]] = defaultdict(dict)
    for parent_directory, list_of_file_paths in files_grouped_by_parent_directory.items():
        target_extension_file_paths_in_this_listing = [
            file_path for file_path in list_of_file_paths
            if file_path.suffix.lstrip('.').lower() in target_extensions_set
        ]
        if not target_extension_file_paths_in_this_listing:
            continue
        hash_digests_for_this_listing: set[str] = set()
        for target_extension_file_path in target_extension_file_paths_in_this_listing:
            if target_extension_file_path not in hash_digest_cache_by_path:
                hash_digest_cache_by_path[target_extension_file_path] = compute_file_content_hash_digest(
                    target_extension_file_path, hash_algorithm_name,
                )
            hash_digests_for_this_listing.add(hash_digest_cache_by_path[target_extension_file_path])
        if len(hash_digests_for_this_listing) != 1:
            # listing has internally-disagreeing target-ext files; exclude it
            continue
        single_hash_digest_for_listing = next(iter(hash_digests_for_this_listing))
        listings_indexed_by_their_target_hash_digest[single_hash_digest_for_listing][parent_directory] = list_of_file_paths
    return [
        subgroup_files_by_parent_directory
        for subgroup_files_by_parent_directory in listings_indexed_by_their_target_hash_digest.values()
        if len(subgroup_files_by_parent_directory) >= 2
    ]


def build_cross_directory_matches(
    grouped_files_by_stem_key: dict[str, list[Path]],
) -> list[tuple[str, dict[Path, list[Path]]]]:
    """
    Returns list of (stem_key, {parent_directory: [files...]}) where parent_directory
    count is >= 2 (i.e. matches span multiple folders).
    """
    cross_directory_matches: list[tuple[str, dict[Path, list[Path]]]] = []
    for stem_key, list_of_file_paths in grouped_files_by_stem_key.items():
        files_grouped_by_parent_directory: dict[Path, list[Path]] = defaultdict(list)
        for file_path in list_of_file_paths:
            files_grouped_by_parent_directory[file_path.parent].append(file_path)
        if len(files_grouped_by_parent_directory) >= 2:
            cross_directory_matches.append((stem_key, dict(files_grouped_by_parent_directory)))
    cross_directory_matches.sort(key=lambda item: item[0])
    return cross_directory_matches


def read_single_logical_keypress_from_terminal(debug_print_raw_bytes: bool = False) -> str:
    """
    Reads one logical keypress, draining multi-byte escape sequences as a single unit.
    Returns:
        - a single character (e.g. '1', ' ', 'q') for normal keys
        - a digit character '0'..'9' if the sequence matches a known numpad
          application-mode code (ESC O p..y) or CSI numpad code (ESC [ ... ~)
        - a synthetic token like 'ESC:<hexbytes>' for unrecognized escape sequences
    """
    file_descriptor_for_stdin = sys.stdin.fileno()
    original_terminal_settings = termios.tcgetattr(file_descriptor_for_stdin)
    try:
        tty.setcbreak(file_descriptor_for_stdin)
        first_byte_character = sys.stdin.read(1)
        collected_bytes_for_debug = [first_byte_character]
        if first_byte_character != '\x1b':
            if debug_print_raw_bytes:
                print(f"    [debug] raw bytes: {[hex(ord(c)) for c in collected_bytes_for_debug]}")
            return first_byte_character
        # ESC seen — drain any follow-on bytes (short timeout so a lone ESC still works).
        accumulated_escape_sequence_characters: list[str] = []
        while True:
            ready_for_read, _, _ = select.select([sys.stdin], [], [], 0.05)
            if not ready_for_read:
                break
            next_byte_character = sys.stdin.read(1)
            accumulated_escape_sequence_characters.append(next_byte_character)
            collected_bytes_for_debug.append(next_byte_character)
            if len(accumulated_escape_sequence_characters) > 16:
                break
        if debug_print_raw_bytes:
            print(f"    [debug] raw bytes: {[hex(ord(c)) for c in collected_bytes_for_debug]}")
        if not accumulated_escape_sequence_characters:
            return '\x1b'
        # Numpad in application mode: ESC O <final>
        if accumulated_escape_sequence_characters[0] == 'O' and len(accumulated_escape_sequence_characters) >= 2:
            final_byte = accumulated_escape_sequence_characters[1]
            if final_byte in NUMPAD_APPLICATION_MODE_FINAL_BYTE_TO_DIGIT_CHARACTER:
                return NUMPAD_APPLICATION_MODE_FINAL_BYTE_TO_DIGIT_CHARACTER[final_byte]
        # Numpad/CSI normal mode: ESC [ <digits> ~  (e.g. ESC [ 1 ~ for some Home/Insert variants — not a digit)
        # If the sequence is just ESC [ <single digit> with nothing after, treat it as that digit (some terms).
        if accumulated_escape_sequence_characters[0] == '[' and len(accumulated_escape_sequence_characters) == 2:
            possible_digit = accumulated_escape_sequence_characters[1]
            if possible_digit.isdigit():
                return possible_digit
        return 'ESC:' + ''.join(f'{ord(c):02x}' for c in accumulated_escape_sequence_characters)
    finally:
        termios.tcsetattr(file_descriptor_for_stdin, termios.TCSADRAIN, original_terminal_settings)


def render_match_group_to_terminal(
    match_index: int,
    total_match_count: int,
    stem_key: str,
    files_grouped_by_parent_directory: dict[Path, list[Path]],
    ordered_parent_directories: list[Path],
) -> None:
    print("\n" + "=" * 78)
    print(f"[{match_index + 1}/{total_match_count}]  match key: '{stem_key}'")
    print("=" * 78)
    for listing_number, parent_directory in enumerate(ordered_parent_directories, start=1):
        print(f"  ({listing_number}) {parent_directory}")
        for file_path in sorted(files_grouped_by_parent_directory[parent_directory]):
            file_size_bytes = file_path.stat().st_size if file_path.exists() else 0
            print(f"        {file_path.name}   [{format_size(file_size_bytes)}]")
    print("\n  Press 1-9 to KEEP that listing (delete others), SPACE to skip, q to quit.")


def format_size(size_in_bytes: int) -> str:
    for unit_label in ('B', 'KB', 'MB', 'GB', 'TB'):
        if size_in_bytes < 1024:
            return f"{size_in_bytes:.1f} {unit_label}"
        size_in_bytes /= 1024
    return f"{size_in_bytes:.1f} PB"


def find_files_present_in_other_listings_but_missing_from_chosen_listing(
    files_grouped_by_parent_directory: dict[Path, list[Path]],
    ordered_parent_directories: list[Path],
    chosen_listing_index_zero_based: int,
) -> list[Path]:
    chosen_parent_directory = ordered_parent_directories[chosen_listing_index_zero_based]
    filenames_already_in_chosen_listing = {
        file_path.name for file_path in files_grouped_by_parent_directory[chosen_parent_directory]
    }
    missing_source_file_paths: list[Path] = []
    for listing_index, parent_directory in enumerate(ordered_parent_directories):
        if listing_index == chosen_listing_index_zero_based:
            continue
        for file_path in files_grouped_by_parent_directory[parent_directory]:
            if file_path.name not in filenames_already_in_chosen_listing:
                missing_source_file_paths.append(file_path)
    return missing_source_file_paths


def copy_missing_files_into_chosen_listing_directory(
    missing_source_file_paths: list[Path],
    chosen_parent_directory: Path,
    dry_run_mode: bool,
) -> None:
    import shutil
    for source_file_path in missing_source_file_paths:
        destination_file_path = chosen_parent_directory / source_file_path.name
        if destination_file_path.exists():
            print(f"    SKIP-COPY (already exists at destination): {destination_file_path}")
            continue
        if dry_run_mode:
            print(f"    [DRY-RUN] would copy: {source_file_path} -> {destination_file_path}")
        else:
            try:
                shutil.copy2(source_file_path, destination_file_path)
                print(f"    COPIED: {source_file_path} -> {destination_file_path}")
            except OSError as copy_error:
                print(f"    ERROR copying {source_file_path}: {copy_error}", file=sys.stderr)


def delete_files_in_unchosen_listings(
    files_grouped_by_parent_directory: dict[Path, list[Path]],
    ordered_parent_directories: list[Path],
    chosen_listing_index_zero_based: int,
    dry_run_mode: bool,
    debug_print_raw_bytes: bool = False,
) -> None:
    chosen_parent_directory = ordered_parent_directories[chosen_listing_index_zero_based]
    print(f"\n  KEEPING: {chosen_parent_directory}")

    missing_source_file_paths = find_files_present_in_other_listings_but_missing_from_chosen_listing(
        files_grouped_by_parent_directory, ordered_parent_directories, chosen_listing_index_zero_based,
    )
    if missing_source_file_paths:
        print("\n  The following files exist in to-be-deleted listings but NOT in the keep location:")
        for source_file_path in missing_source_file_paths:
            print(f"    - {source_file_path}")
        print("\n  Press 1 to COPY these missing files into the keep location first, then delete originals.")
        print("  Press 2 to CONTINUE WITHOUT COPYING (just delete).")
        print("  Press SPACE to ABORT this group (no copy, no delete).")
        while True:
            copy_decision_key = read_single_logical_keypress_from_terminal(debug_print_raw_bytes)
            if copy_decision_key == '1':
                copy_missing_files_into_chosen_listing_directory(
                    missing_source_file_paths, chosen_parent_directory, dry_run_mode,
                )
                break
            if copy_decision_key == '2':
                print("  proceeding without copying missing files.")
                break
            if copy_decision_key == ' ':
                print("  aborted — no files deleted.")
                return
            print(f"  unrecognized key '{copy_decision_key}'. press 1, 2, or SPACE.")

    for listing_index, parent_directory in enumerate(ordered_parent_directories):
        if listing_index == chosen_listing_index_zero_based:
            continue
        for file_path in files_grouped_by_parent_directory[parent_directory]:
            if dry_run_mode:
                print(f"    [DRY-RUN] would delete: {file_path}")
            else:
                try:
                    file_path.unlink()
                    print(f"    DELETED: {file_path}")
                except OSError as deletion_error:
                    print(f"    ERROR deleting {file_path}: {deletion_error}", file=sys.stderr)


def run_interactive_dedupe_session(
    root_paths: list[Path],
    dry_run_mode: bool,
    separator_characters: str,
    target_extensions_set: set[str],
    hash_algorithm_name: str,
    debug_print_raw_bytes: bool = False,
) -> None:
    print(f"Scanning {len(root_paths)} root path(s)... break-chars: {list(separator_characters)!r}")
    print(f"Hash-match required for extensions: {sorted(target_extensions_set)} using {hash_algorithm_name}")
    grouped_files_by_stem_key = collect_files_grouped_by_normalized_stem(root_paths, separator_characters)
    cross_directory_matches = build_cross_directory_matches(grouped_files_by_stem_key)
    print(f"Found {len(cross_directory_matches)} candidate match group(s) spanning 2+ directories.")
    print(f"Verifying content hashes (this may take a while for large model files)...")

    hash_digest_cache_by_path: dict[Path, str] = {}
    hash_verified_matches: list[tuple[str, dict[Path, list[Path]]]] = []
    for candidate_index, (stem_key, files_grouped_by_parent_directory) in enumerate(cross_directory_matches, start=1):
        print(f"  [{candidate_index}/{len(cross_directory_matches)}] hashing group '{stem_key}'...", flush=True)
        hash_matched_subgroups = partition_candidate_group_into_hash_matched_subgroups(
            files_grouped_by_parent_directory, target_extensions_set, hash_algorithm_name, hash_digest_cache_by_path,
        )
        for subgroup_index, subgroup_files_by_parent_directory in enumerate(hash_matched_subgroups):
            subgroup_label = stem_key if len(hash_matched_subgroups) == 1 else f"{stem_key}#variant{subgroup_index + 1}"
            hash_verified_matches.append((subgroup_label, subgroup_files_by_parent_directory))
    cross_directory_matches = hash_verified_matches
    print(f"After hash verification: {len(cross_directory_matches)} confirmed match group(s).")

    if dry_run_mode:
        print("DRY-RUN MODE: no files will actually be deleted.")
    if not cross_directory_matches:
        return

    for match_index, (stem_key, files_grouped_by_parent_directory) in enumerate(cross_directory_matches):
        ordered_parent_directories = sorted(files_grouped_by_parent_directory.keys())
        # Re-check that files still exist (earlier deletions may have removed some).
        ordered_parent_directories = [
            parent_directory for parent_directory in ordered_parent_directories
            if any(file_path.exists() for file_path in files_grouped_by_parent_directory[parent_directory])
        ]
        if len(ordered_parent_directories) < 2:
            continue
        render_match_group_to_terminal(
            match_index, len(cross_directory_matches), stem_key,
            files_grouped_by_parent_directory, ordered_parent_directories,
        )
        while True:
            pressed_key = read_single_logical_keypress_from_terminal(debug_print_raw_bytes)
            if pressed_key == ' ':
                print("  skipped.")
                break
            if pressed_key.lower() == 'q':
                print("  quitting.")
                return
            if pressed_key.isdigit() and pressed_key != '0':
                chosen_listing_index_one_based = int(pressed_key)
                if 1 <= chosen_listing_index_one_based <= len(ordered_parent_directories):
                    delete_files_in_unchosen_listings(
                        files_grouped_by_parent_directory,
                        ordered_parent_directories,
                        chosen_listing_index_one_based - 1,
                        dry_run_mode,
                        debug_print_raw_bytes,
                    )
                    break
                print(f"  invalid number (max {len(ordered_parent_directories)}). try again.")
                continue
            print(f"  unrecognized key. press 1-{len(ordered_parent_directories)}, SPACE, or q.")
    print("\nDone.")


def main() -> None:
    argument_parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    argument_parser.add_argument('paths', nargs='+', help='Root directories to scan (typically 3).')
    argument_parser.add_argument('--dry-run', action='store_true', help='Show what would be deleted without deleting.')
    argument_parser.add_argument('--debug-keys', action='store_true', help='Print raw byte values of each keypress.')
    argument_parser.add_argument(
        '--break-chars',
        default=DEFAULT_SEPARATOR_CHARACTERS_FOR_STEM_TRUNCATION,
        help=(f"Characters that truncate the normalized stem key. "
              f"Pass as a single string, e.g. --break-chars '[(.' "
              f"Default: {DEFAULT_SEPARATOR_CHARACTERS_FOR_STEM_TRUNCATION!r}"),
    )
    argument_parser.add_argument(
        '--hash-extensions',
        default=DEFAULT_TARGET_EXTENSIONS_REQUIRING_HASH_MATCH,
        help=(f"Comma-separated extensions (no dots) that MUST have matching content hashes "
              f"across listings for the group to qualify as a real match. "
              f"Default: {DEFAULT_TARGET_EXTENSIONS_REQUIRING_HASH_MATCH!r}"),
    )
    argument_parser.add_argument(
        '--hash-algorithm',
        default=DEFAULT_HASH_ALGORITHM_NAME,
        help=f"Hash algorithm name (passed to hashlib.new). Default: {DEFAULT_HASH_ALGORITHM_NAME!r}",
    )
    parsed_arguments = argument_parser.parse_args()
    root_paths_as_path_objects = [Path(raw_path_string).expanduser().resolve() for raw_path_string in parsed_arguments.paths]
    target_extensions_set_normalized = {
        extension_string.strip().lstrip('.').lower()
        for extension_string in parsed_arguments.hash_extensions.split(',')
        if extension_string.strip()
    }
    run_interactive_dedupe_session(
        root_paths_as_path_objects,
        parsed_arguments.dry_run,
        parsed_arguments.break_chars,
        target_extensions_set_normalized,
        parsed_arguments.hash_algorithm,
        parsed_arguments.debug_keys,
    )


if __name__ == '__main__':
    main()
