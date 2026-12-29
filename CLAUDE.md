# CLAUDE.md

Guidance for Claude Code when working on PiKaraoke.

## Project Overview

PiKaraoke is a karaoke system for Raspberry Pi, Windows, macOS, and Linux. Web interface for YouTube song search, queuing, and playback with pitch shifting and streaming.

## Core Principles

**Single-owner maintainability:** Code clarity over documentation. Simplicity over flexibility. One source of truth.

## Refactoring

**Refactor iteratively as you work.** When touching code:

- Extract classes when a module has multiple responsibilities (like `Browser` was extracted from utilities)
- Extract functions when logic is repeated or a function exceeds ~50 lines
- Rename unclear variables/functions immediately
- Delete dead code - never comment it out. When new code supersedes existing methods, remove the old methods and their tests in the same commit
- Update related code consistently (no half-migrations)

**When to refactor:**

- Code you're modifying is hard to understand
- You're adding a third similar pattern (rule of three)
- A function/class is doing too many things

**When NOT to refactor:**

- Unrelated code "while you're in the area"
- Working code that you're not modifying
- To add flexibility you don't need yet

## Code Style

- PEP 8, 4 spaces, meaningful names
- Type hints required: modern syntax (`str | None`) — Python 3.10+ is the minimum, no `from __future__ import annotations` needed
- Concise docstrings for public APIs - explain "why", not "how"
- No emoji or unicode emoji substitutes

## Filename Conventions

YouTube video filenames use exactly 11-character IDs:

- PiKaraoke format: `Title---dQw4w9WgXcQ.mp4` (triple dash)
- yt-dlp format: `Title [dQw4w9WgXcQ].mp4` (brackets)

Only support these two patterns.

## Error Handling

- Catch specific exceptions, never bare `except:`
- Log errors, never swallow silently
- Use context managers for resources

## Testing

- pytest with mocked external I/O and subprocess operations only
- Test business logic and integration points
- Skip trivial getters/setters
- Use real `EventSystem` and `PreferenceManager` instances (they're lightweight)

## Code Quality

```bash
# Run pre-commit checks
uv run pre-commit run --config code_quality/.pre-commit-config.yaml --all-files
```

Tools: Black (100 char), isort, pycln, pylint, mdformat.

Never commit to `master` directly.

## Pull Requests

PRs must include a test plan: a minimal checklist targeting only the changes made, enabling quick manual verification.

## What NOT to Do

- Add unrequested features
- Add error handling for impossible states
- Create abstractions for single uses
- Write speculative "future-proofing" code
- Commit debug prints or commented code

## Features to add (leeyanhuilyh fork)

Refer to .claude/requirements.md for the features to be added by leeyanhuilyh. That document will contain features planned, user stories, requirements, and stage of implementation for each feature. Every new feature must be added to it, including one asked for without being planned there first: the PR that builds the feature adds its section to requirements.md and its paragraph to progress.md. To update progress of requirements, please update the section of Stage of Implementation, then update .claude/progress.md, which contains a more detailed progress writeup of the requirement. Upon the merge of a PR, please update these documents with their progress.

When updating the progress for each feature, keep the write-up concise, it should only be at max 1 paragraph.

## Versioning (leeyanhuilyh fork)

This repo is forked from v1.23.0 (commit ded036a) of the publicly released PiKaraoke. Fork versions follow `<PiKaraoke release>+yh.N`, for example `1.23.0+yh.1`.

- `pikaraoke/version.py` is the only place to edit the version. `pyproject.toml` reads it from there.
- N goes up by 1 in each PR to `master`, and never resets.
- The PiKaraoke release number changes only when one of its releases is merged into the fork, so merge upstream at a release, not between releases. For example, `1.23.0+yh.7` becomes `1.24.0+yh.8`.
- PyPI and Docker Hub do not accept the `+`, so publishing there would need another format.
