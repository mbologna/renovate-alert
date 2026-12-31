# Upkeep checks

Five optional checks add entries to the [needs-you](needs-you.md) message,
under its rules: an entry is sent when it first appears or gains a new reason,
and again in the Monday reminder while it lasts. A number that merely changes
(more minutes used, a token a day closer to expiry) is no news. Each is off
unless set to `on` (any value other than `on` or `off` stops the run), and each
reads with the needs-you tokens. A check that can't be read keeps its entries
from the last good read and fails the run, as a forge does. The code is in
`src/renovate_alert/needs_you.py`.

## GitLab usage

`GITLAB_USAGE=on` lists the CI minutes `GITLAB_NAMESPACE` has used this month,
against `GITLAB_MINUTES_QUOTA` (default 400, the Free tier's), and the same
projected linearly to the end of the month. It is listed once the minutes used
reach `GITLAB_MINUTES_WARN` percent of the quota (default 75), or the
projection reaches `GITLAB_MINUTES_PROJECTED_WARN` percent (default 100). No
projection is made until `GITLAB_MINUTES_PROJECT_AFTER_DAYS` full days of the
month have passed (default 7), as one release build on the 1st projects to
thirty.

Each project whose repository and LFS objects reach `GITLAB_STORAGE_WARN`
percent (default 80) of `GITLAB_STORAGE_LIMIT_GIB` (default 10) is listed, with
a link to the project's usage quotas page. That is the Free tier's limit: 10 GiB
per project, counting the repository and LFS only. The container registry counts
against no limit, so the run only prints its total. The minutes entry links the
namespace's usage quotas page.

Both come from GitLab's GraphQL API (`ciMinutesUsage`, and each project's
`statistics` under `namespace.projects`, subgroups included), which works for a user namespace and a
group alike. The check needs `GITLAB_TOKEN` and `GITLAB_NAMESPACE`, a token
with the `read_api` (or `api`) scope, and the token's user must own the
namespace. It skips, sending nothing, when:

- the token's scopes (from `GET /personal_access_tokens/self`) lack both, with
  `GitLab usage skipped: GITLAB_TOKEN has no read_api scope (api works too).`;
- GraphQL answers HTTP 401 or 403;
- no project has storage statistics (storage only), with `GitLab storage
  skipped: no storage statistics (the token's user must own the namespace).`

A namespace that GraphQL can't find counts as a failed read.

## GitHub usage

`GITHUB_USAGE=on` lists the Actions minutes `GITHUB_OWNER`'s private
repositories have used this month, against `GITHUB_MINUTES_QUOTA` (default
2000, the Free plan's included minutes), and the same projected linearly to the
end of the month, with the same thresholds and wait as the GitLab minutes:
`GITHUB_MINUTES_WARN` (75), `GITHUB_MINUTES_PROJECTED_WARN` (100) and
`GITHUB_MINUTES_PROJECT_AFTER_DAYS` (7). Public repositories' minutes are free
and not counted. With a $0 spending limit GitHub doesn't start a private
repository's jobs once the minutes are used up, so this is the warning before
CI stops. The entry, and the line the run prints, name the three private
repositories that used the most. The entry links the account's billing usage
page.

The minutes come from GitHub's billing usage report
(`GET /users/{owner}/settings/billing/usage?year=&month=`, the rows with
product `actions` and unit `Minutes`; quantities are billed minutes). Its
rows name repositories without their visibility, so the private ones are those
`GET /user/repos?visibility=private&affiliation=owner` lists, archived ones
included; a private repository deleted after its runs is missed. It works for a
user account, not an organization. The check needs `GITHUB_TOKEN` and
`GITHUB_OWNER`, and the token must be the owner's and read billing: on a
fine-grained token the account permission Plan set to read, on a classic token
the `user` scope. It skips, sending nothing, when the report answers HTTP 401,
403 or 404, with `GitHub usage skipped: the billing usage report answered HTTP
<code>; GITHUB_TOKEN needs the account's Plan read permission (fine-grained) or
the user scope (classic).`

GitHub keeps no history of a repository's visibility, so the rows follow
today's: a repository made private since its runs counts minutes that were
free, and one made public since misses minutes that counted. In December 2026
the rows added up to 2398 of 2000 (650 of them free runs of a repository made
private two days later), while GitHub had counted 2001. The billing usage
summary (`GET /users/{owner}/settings/billing/usage/summary?year=&month=`)
gives what GitHub billed beyond the included minutes (`netQuantity` of the
Actions minutes rows), which is exact, so it decides. Billed minutes mean the
included ones are used up, and the check reports the quota plus the billed
minutes. With nothing billed, the rows' sum is capped at the quota. When the
two differ, the line gives the rows' own sum. If the summary answers HTTP 401,
403 or 404, the rows' sum stands alone.

## Token expiry

`TOKEN_EXPIRY=on` lists `GITHUB_TOKEN` and `GITLAB_TOKEN` when they expire
within `TOKEN_EXPIRY_DAYS` (default 30), or have expired. It needs at least one
of them. GitHub's expiry comes from the `github-authentication-token-expiration`
header of an authenticated call (`/rate_limit`), GitLab's from `GET
/personal_access_tokens/self`; a GitLab token that endpoint can't describe
(HTTP 401, 403 or 404) is skipped. A token with no expiry date is not listed,
nor is a Forgejo token, as Forgejo tokens don't expire. The log gives each
date; token values are never printed.

## Disabled workflows

`DISABLED_WORKFLOWS=on` lists the GitHub workflows whose state is
`disabled_inactivity` in `GITHUB_OWNER`'s non-archived repositories. GitHub
stops scheduled workflows in a public repository after 60 days without
activity, without telling anyone. The repositories come from the search
`user:<owner> archived:false`, the workflows from `GET
/repos/{owner}/{repo}/actions/workflows`, which the fine-grained token's
Actions permission covers. It needs `GITHUB_TOKEN` and `GITHUB_OWNER`.

## Version holds

`VERSION_HOLDS=on` lists every `packageRules` entry with `allowedVersions` in
every Renovate config: `CONFIG_PRESETS` and each repository's own, read as
described in [age-gates.md](age-gates.md#exceptions-age_exceptions) (from the
default branch, plain JSON only; a config that can't be read is skipped here
and listed by `AGE_EXCEPTIONS`). With `HOLDS_REPO` set, it reads only
`HOLDS_FILE` (default `renovate.json`) of `HOLDS_REPO`, through the contents
API of `HOLDS_FORGE`: `forgejo` (default, at `FORGEJO_URL`), `github` or
`gitlab` (at `GITLAB_URL`), which then needs that forge's token.

Each hold is listed with what it matches (the first of `matchPackageNames`,
`matchDepNames`, `matchPackagePatterns`, `matchPackagePrefixes`,
`matchSourceUrls` and `matchSourceUrlPrefixes` that is set, else
`packageRules[<n>]`) and its `description`, so a hold put in place until
something upstream changes isn't forgotten.

Holds are never news by themselves. They go out on the first run after the
check is switched on, then on a Monday at least 28 days after the last time
(every fourth Monday), in that day's message. A delivery that fails is retried
on the next run.
