# AGENTS.md

Repository instructions for `mattppal/xqc-skills`.

## Layout

Canonical source skills live under `skills/<name>/`:

```text
skills/<name>/
├── SKILL.md
├── scripts/
├── references/
└── tests/
```

Install output directories such as `.agents/skills/` stay untracked and ignored via `.gitignore`.

## Skill Requirements

`tools/validate.py` enforces every structural constraint in CI:

- `SKILL.md` stays at or under 250 lines.
- YAML frontmatter uses only allowed Agent Skills keys: `name`, `description`, `license`, `compatibility`, `metadata`, `allowed-tools`.
- Frontmatter `name` is kebab-case and matches the parent directory name.
- Follow `principle-encode-lessons-in-structure`: ship zero-dependency Python 3 scripts in `scripts/` that enforce the skill's rules mechanically, backed by behavior tests in `tests/test_*.py`.

## Verification

Run validation and all skill tests before pushing:

```bash
python3 tools/validate.py
npx --yes skills add . --list
```
