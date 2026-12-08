# repo-checks

Shared checks for cdfarkas repositories. Today there is one: the decision records (ADRs) and the
living docs that must follow them.

## What the ADR check enforces

`check-adr.py` (Python 3, standard library only) reads the ADR folder, `docs/adr` by default:

- each file is named `NNNN-short-title.md`, numbers run from `0000` without gaps, and the first
  line is `# ADR NNNN — title`;
- each has the sections Status, Context, Decision and Consequences, once each;
- the Status section is one line: `Proposed`, `Accepted (YYYY-MM-DD).`,
  `Superseded by ADR NNNN (YYYY-MM-DD).`, or another configured status with its date;
- a superseding ADR exists, is newer, is accepted or itself superseded, and cites the one it
  replaces;
- every accepted ADR is cited in a living doc, and every ADR a living doc cites exists and is
  accepted;
- on a pull request, against its base: an accepted ADR is never deleted, renamed or rewritten,
  only its status may change, and a superseded or retired one does not change at all.

ADR 0000 is the template and only has to follow the name, title and section rules. A repository
without the ADR folder passes; the pull request that adds it is checked.

What it cannot see: that a sentence in a living doc is stale. When an ADR is accepted or
superseded, rereading the docs that speak of the subject is still a human (or agent) task.

Start a new ADR folder from [`templates/0000-template.md`](templates/0000-template.md).

## Use it in a repository

Add `.github/workflows/adr.yml`, pinned to a full commit SHA of this repository:

```yaml
name: adr
on:
  pull_request:
  push:
    branches: [main]
permissions:
  contents: read
jobs:
  adr:
    uses: cdfarkas/repo-checks/.github/workflows/adr.yml@<full-commit-sha> # main
```

The check then shows as `adr / check`. The workflow runs `check-adr.py` from the same commit as
the pinned workflow, so the SHA pins both. Renovate updates the SHA thanks to the `# main` comment.

Locally, from the repository root: `python3 path/to/check-adr.py origin/main`.

## Config

Optional, in `.github/adr-check.json` of the calling repository. Every key is optional; these are
the defaults:

```json
{
  "adr_dir": "docs/adr",
  "living_docs": ["CLAUDE.md", "README.md", "agents/README.md", "docs/how-these-skills-are-built.md"],
  "statuses": ["Proposed", "Accepted", "Superseded"],
  "legacy_before": 0
}
```

- `living_docs`: the files that must cite each accepted ADR. Each one must exist.
- `adr_dir` and `living_docs` are relative to the repository root and must stay inside it: no
  absolute path, no `..`, no symlink leading out. In the ADR folder only regular `.md` files are
  read.
- `statuses`: must hold `Accepted`. Any word besides the three above, such as `Deprecated`, is a
  retired status written `Deprecated (YYYY-MM-DD).`: it is not cited in living docs and, once on
  the base branch, does not change.
- `legacy_before`: for a repository whose older ADRs predate these rules, the number of its first
  ADR that follows them (0, the default, means none is legacy). The ADRs numbered below it are
  skipped: their status, title and sections are not checked, they need not be cited, and a living
  doc may cite them whatever their status. The numbers from `legacy_before` up run without gaps,
  and ADR `legacy_before - 1` must exist. On a pull request a legacy ADR is still never deleted or
  renamed, only its Status section may change, and no new file may take a number below
  `legacy_before`. The success line says how many ADRs were skipped as legacy.

A typical repository needs only its own list, for example
`{"living_docs": ["README.md", "docs/architecture.md"]}`.

## Develop

```sh
python3 check-adr.py --self-test
```

CI runs the self-test on Linux and Windows, and calls the reusable workflow on this repository.

## License

[Apache-2.0](LICENSE).
