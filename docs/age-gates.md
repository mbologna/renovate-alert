# Release ages

Two optional checks of the needs-you message watch the age policy: how long a
release must exist before Renovate may merge it. `MERGED_AGE` reads what was
merged, `AGE_EXCEPTIONS` the configs that allow less. Both are off unless set
to `on`, read with the needs-you tokens, and list problems, which go to
`APPRISE_URL` even with `NEEDS_YOU_INFO_URL` set. The code is in
`src/renovate_alert/needs_you.py`.

## The policy

| Update | Days | Variable |
|---|---|---|
| patch | 7 | `AGE_PATCH_DAYS` |
| minor | 14 | `AGE_MINOR_DAYS` |
| major | 30 | `AGE_MAJOR_DAYS` |
| digest of an image (`AGE_DIGEST_DATASOURCES`, default `docker`) | 2 | `AGE_DIGEST_DAYS` |
| digest of a GitHub Action | 7 | `AGE_ACTIONS_DIGEST_DAYS` |

Other digests (a git branch's commit) have no policy. Pins, lock file
maintenance, rollbacks, replacements and bumps bring no new release and are
never checked. Your own builds, which the policy lets through at once, are
left out: a dependency whose name or package name matches one of `OWN_NAMES`,
and a rule that only matches such names (or only `OWN_DATASOURCES`). Both are
empty by default, so nothing counts as your own.

`OWN_NAMES` takes Renovate match patterns, comma-separated: globs, exact names
and `/regex/`. Anchor them to the owner position, on the hosts where the
namespace is yours (`mbologna/**`, `ghcr.io/mbologna/**`,
`registry.gitlab.com/mbologna/**`), and list unscoped packages by exact name: a
`mbologna` segment anywhere in a name (another account's
`ghcr.io/x/mbologna/y`, `quay.io/mbologna`) belongs to someone else. A rule
counts as your own if one of its name matchers lists only patterns that
`OWN_NAMES` matches, so `mbologna/**` does and a loose `**/mbologna/**`
doesn't. Source URLs never count: a package's own metadata sets them.
`OWN_PATTERN`, text anywhere in a name, package or source URL, is the older,
looser form.

## Merged PRs (MERGED_AGE)

Each run reads the Renovate PRs merged in the last `MERGED_AGE_LOOKBACK_DAYS`
(default 3):

- GitHub: the search `is:pr is:merged author:app/renovate user:<owner>
  merged:>=<day>`;
- GitLab: `GITLAB_NAMESPACE`'s merged MRs from `renovate/` branches, updated
  in the window (project by project in a user namespace);
- Forgejo: each of `FORGEJO_REPOS`' closed PRs from `renovate/` branches with a
  merge time, most recently updated first, until a page falls wholly outside
  the window.

Every row of a PR's update table (the one with Update and Released columns:
the shared preset's `prBodyColumns`) is one update. Its age is the merge date
less the Released date, in whole days. That can be up to a day more than the
real age, never less, so an update is listed only when it is certainly younger
than the policy: "traefik 3.6.1 → 3.6.2: merged 3 days after its release;
policy 7 days (patch)". A patch, minor or major merged with no release date
("—") is listed too; a digest without one isn't, as a rebuild often has none.

The datasource, manager and package come from a hidden marker the preset puts
at the end of each Released cell:

```
<!-- ra manager={{manager}} datasource={{datasource}} package={{packageName}} source={{sourceUrl}} -->
```

They pick a digest's policy and test the exceptions. A row without it (a PR
whose text predates the marker) is checked by its update type alone, with a
digest taken as an image's, and what it finds is a note, not a problem: its
exceptions couldn't be checked.

An update that a rule of the shared presets (`CONFIG_PRESETS`) or of its
repository's own config allows is not listed, provided it waited as long as
that rule asks: those rules are the exceptions below, listed by
`AGE_EXCEPTIONS`. A rule is tested with Renovate's `matchDepNames`,
`matchPackageNames` (package, else name), `matchDatasources`, `matchManagers`
and `matchUpdateTypes`: exact names, globs (`*` within a path segment, `**`
across them) and `/regex/flags`, `!` negating; every one of those the rule
sets must match. Its other matchers (files, current value, JSONata) are not
tested. The configs are read only when a row is young.

A PR labelled `SECURITY_LABEL` (default `security`) is not listed at all: it
is a security fix merged before the gate on purpose. image-cve-alert labels
each Renovate PR it expedites so, and puts its proof ("Expedited by
image-cve-alert on ...") in a comment, which the PR body doesn't carry.

A finding is sent once: its key stays in the state while the PR is in the
window, so a run that fails or is skipped loses nothing as long as the next
comes within it. PRs merged earlier aren't read.

## Exceptions (AGE_EXCEPTIONS)

Lists every rule that lets an update in sooner than the policy:

- a `packageRules` entry, or the top level, whose `minimumReleaseAge` is
  shorter than the policy for an update type it covers (its
  `matchUpdateTypes`, else all of them);
- one with `minimumReleaseAgeBehaviour: timestamp-optional` for patches,
  minors or majors, which lets an update with no release date through with no
  wait (digests may be waived).

Digests count only in a rule that names what it applies to (packages,
datasources or managers): a rule for every digest is a base that later rules
refine per datasource. Disabled rules and your own builds' rules are left out.
Each entry has the rule's description: "custom.kodi: minimumReleaseAge 0 days
(policy 7 days for patch, 14 days for minor, 30 days for major)".

The configs read are `CONFIG_PRESETS` (`owner/repo:path` on GitHub,
comma-separated), then for every repository with a Dependency Dashboard on
GitHub (`GITHUB_OWNER`) and GitLab (`GITLAB_NAMESPACE`), and each of
`FORGEJO_REPOS`, the first of `renovate.json`, `.github/renovate.json`,
`.gitlab/renovate.json` and `.renovaterc.json`. A config that isn't plain JSON
(JSON5), or a repository with none of those files, is listed as not read.

The exceptions are problems, but lasting ones. All of them are listed when one
is new (the new one flagged), then every fourth Monday, on the holds' schedule
(the first run after the check is on, then a Monday at least 28 days after the
last listing). A delivery that fails is retried the next run. A rule that goes
away leaves the state, so it counts as new if it comes back.

The configs are read once a run and shared with the version holds and the
merged PRs.

## Manual review rules (MANUAL_REVIEW_RULES)

For a policy where every update automerges once it has passed its age gate and
CI, lists every place in the same configs that sends updates to a person
instead:

- `automerge: false`;
- `MANUAL_REVIEW_LABEL` (`manual-review`) in `labels` or `addLabels`;
- `reviewers`;
- `dependencyDashboardApproval`.

The top level, each top-level object (`major`, `vulnerabilityAlerts`,
`lockFileMaintenance`, ...) and each enabled `packageRules` entry are checked,
your own builds' rules included. A CI check of the same rule covers only the
repository that runs it; this covers every repository with a Dependency
Dashboard. Each entry has the rule's description: "custom.kodi-release:
automerge false, manual-review label".

They are listed with the age gate exceptions, on the same schedule: all of
them when one is new, then every fourth Monday. A rule the owner keeps on
purpose stays listed every four weeks, so it gets looked at again.

## Accepted exceptions (ACCEPTED_EXCEPTIONS)

An exception the owner keeps on purpose is still an exception, but not a
problem to be paged for. `ACCEPTED_EXCEPTIONS` names those rules as
comma-separated `owner/repo:rule` references, the rule as the list names it
(one of its names is enough for a rule with several), such as
`owner/infra:custom.kodi-release`. An accepted rule keeps its schedule (all
the exceptions when one is new, then every fourth Monday) and reads
"..., accepted" in its status line, but with `NEEDS_YOU_INFO_URL` set it goes
in that silent message, with the other entries that wait for you, instead of
the problems'. Without `NEEDS_YOU_INFO_URL` there is no silent message, so it
stays with the problems. When either message fails, all the exceptions are
sent again on the next run.
