# hash-match-model-cleanup-script

Interactive CLI for finding and removing duplicate model files (loras,
checkpoints, etc.) spread across multiple folders or drives. Uses **content
hashing** so it never deletes a file unless it has a true byte-for-byte
duplicate elsewhere — even when filenames differ slightly due to embedded tags.

## Use case

If you run multiple ComfyUI / Stable Diffusion installs, or have shuffled
models between drives over time, you probably have the same `.safetensors`
sitting in three places eating disk space. Plain filename matching is
unreliable because:

- Sidecar files: `mymodel.safetensors`, `mymodel.png`, `mymodel.json`,
  `mymodel.preview.png` all belong to one model.
- Filename tags: you may have renamed copies like
  `mymodel(tag=anime).safetensors` or `mymodel[v2].safetensors`.
- Same filename, different file: two unrelated loras can share a name.

This tool groups files by a normalized stem, then **verifies with a content
hash** that the model file (e.g. `.safetensors`) is genuinely identical
before showing the match. You then pick one location to keep with a single
keypress; the others are deleted (with optional copy-over of unique sidecar
files first).

## Features

- Recursively scans 2+ root folders for filename matches.
- Normalizes filenames by truncating at user-specified characters
  (default `[` and `(`) so embedded tags don't break grouping.
- Hashes target-extension files (default: `.safetensors`) with **blake2b**
  to confirm true duplicates. Mismatching files are silently skipped — never
  deleted.
- Within a candidate group, partitions by hash: four files with hashes
  `X, X, Y, Y` become **two** independent 2-way matches.
- Interactive per-match prompt: press `1`-`9` to pick which listing to keep;
  press `SPACE` to skip; press `q` to quit.
- If the to-be-deleted listing has files (sidecars, previews) not present in
  the keep location, you're prompted to copy them over first.
- `--dry-run` mode shows every action without touching disk.
- Numpad-aware: handles terminal application-mode escape sequences so numpad
  digits work the same as top-row digits.

## Requirements

- Python 3.10+ (uses `X | Y` type union syntax). Standard library only — no
  pip dependencies.
- Linux or macOS terminal (`termios` based single-keypress input). Windows
  support is **not** included in the keypress reader; see the `run.bat` notes.

## Quick start

### Linux / macOS

```bash
./run.sh /path/to/loras/A /path/to/loras/B /path/to/loras/C --dry-run
```

Remove `--dry-run` once you've confirmed the output looks right.

### Windows

```cmd
run.bat C:\path\to\lorasA D:\path\to\lorasB E:\path\to\lorasC --dry-run
```

> Note: the interactive single-keypress UI uses POSIX `termios` and will not
> work natively on Windows. Use WSL, or replace `read_single_logical_keypress_from_terminal`
> with `msvcrt.getch()`.

## CLI reference

```
python3 dedupe_loras_interactive.py PATH1 PATH2 [PATH3 ...] [options]

Options:
  --dry-run             Show what would be deleted/copied without doing it.
  --debug-keys          Print raw byte values of each keypress (debugging).
  --break-chars CHARS   Characters that truncate the normalized stem key.
                        Default: '[(' . Example: --break-chars '[(.'
  --hash-extensions LIST
                        Comma-separated extensions (no dots) that MUST have
                        matching content hashes for the group to qualify.
                        Default: 'safetensors' . Example:
                        --hash-extensions safetensors,ckpt,pt
  --hash-algorithm NAME
                        Hash algorithm from hashlib.new. Default: 'blake2b'.
```

## Interactive controls

For each confirmed match group:

```
[1/52]  match key: 'mymodel'
==============================================================================
  (1) /drive_a/loras/illustrious
        mymodel.safetensors     [217.9 MB]
        mymodel.png             [1.0 MB]
  (2) /drive_b/ComfyUI/models/loras/illustrious
        mymodel.safetensors     [217.9 MB]
```

- Press `1`-`9` → keep that listing, delete files in all others.
- Press `SPACE` → skip this match group, do nothing.
- Press `q` → quit immediately.

If the to-be-deleted side has files not present in the keep side, you get:

```
The following files exist in to-be-deleted listings but NOT in the keep location:
  - /drive_a/loras/illustrious/mymodel.png

Press 1 to COPY these missing files into the keep location first, then delete originals.
Press 2 to CONTINUE WITHOUT COPYING (just delete).
Press SPACE to ABORT this group (no copy, no delete).
```

## How matching works

1. **Stem normalization.** For each filename, strip the extension, then
   truncate at the first occurrence of any `--break-chars` character, then
   strip trailing whitespace and lowercase.
   - `MyModel[v2].safetensors` → `mymodel`
   - `mymodel(tag=anime).safetensors` → `mymodel`
   - `mymodel.safetensors` → `mymodel`
2. **Cross-directory grouping.** Files sharing a normalized stem are grouped.
   The group is a *candidate* only if files appear in 2+ distinct parent
   directories.
3. **Hash verification.** Files with target extensions
   (`--hash-extensions`) are hashed. The group is partitioned by hash;
   each partition with 2+ listings becomes a confirmed match.
4. **Listings excluded** from all matches:
   - Listings with no target-extension file (nothing to verify).
   - Listings whose multiple target-ext files internally disagree.

## Safety notes

- Always do `--dry-run` first on a new set of paths.
- Deletions use `Path.unlink()` — **files are not sent to trash**. They are
  permanently removed (subject to filesystem recovery).
- The hash check is the safety net: a file is never deleted unless something
  identical is being kept elsewhere.
- Non-target-extension sidecars (`.json`, `.png`, `.civitai.info`) are
  deleted along with their model unless you opted to copy-then-delete.

## License

MIT.
