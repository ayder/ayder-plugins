# Installing plugins from GitHub (ayder 2.5.12+)

The standard for this repository's plugins: how ayder installs them from GitHub, and how branches and tags are named so that installs resolve. ayder-cli ships the same text in 2.5.12 as `docs/PLUGIN_GITHUB_SOURCES.md`.

## 1. Plugin layout
- A plugin is a directory containing `plugin.toml`, either the repository root or any subdirectory.
- `[plugin] name` is the installed name. `version` is what update checks compare: dotted non-negative integers such as `1.2.0`. A version that does not parse is skipped by the update check.
- Raise `version` on every change that installed copies should see. The update check compares versions, not commits.

## 2. Source forms for `ayder install-plugin <source>`
- `https://github.com/<o>/<r>/<path>`: the path on the default branch.
- `https://github.com/<o>/<r>/tree/<ref>/<path>`: the path at the ref. `/blob/` works the same way.
- `browser-tools`: `https://github.com/ayder/ayder-plugins/browser-tools` on the default branch. (Lands with 2.5.12 branch C.)
- `browser-tools@dev` or `zendriver-tools@feat/x`: the official repo at that ref. (Also branch C.)
- `./dir`, `/abs/dir` or `some/dir`: a local folder. A bare name that is also an existing folder in the current directory installs that folder.
- Percent-encoded refs and paths (`fix/%2312` for `fix/#12`) are decoded once, and the install records the real name.

## 3. How the ref in a URL is resolved
The part after `tree/` or `blob/` is a ref followed by a path, and a ref may contain `/`.
1. Prefixes are tried shortest first: `feat`, then `feat/x`, then `feat/x/plugin`.
2. Each one goes to `GET /repos/<o>/<r>/commits/<candidate>`, with every `/` sent as `%2F`. GitHub accepts a branch, a tag, a full SHA, or an abbreviated SHA of 4 or more hex characters. A 422 means "not a ref, try the next".
3. The first that resolves is the ref, and the rest of the tail is the path. All files are downloaded at that commit SHA.
4. If none resolves: "No branch, tag or commit in <URL> matches a ref of <o>/<r>".

### Naming rules for plugin repositories
- **R1:** don't start a slash branch name with 4 or more hex characters (`2026/release`, `cafe/x`, `dead/beef`, `1234/fix`). The first segment may match an abbreviated commit SHA, and the install then reads the rest as the path and fails. Use a non-hex prefix instead: `release/2026`, `feat/…`, `fix/…`. ayder deliberately leaves this case alone; it is a naming rule.
- **R2:** don't let a tag's name sit on top of a branch's, or the reverse (tag `v1` with branch `v1/fix`). The shorter name wins.
- **R3:** keep plugin directory names distinct from branch and tag names. The first prefix that resolves is taken as the ref.
- **R4:** release tags. A repository that holds one plugin tags releases `v<version>` (`v1.2.0`). A repository that holds several plugins, like this one, tags each one `<plugin>-v<version>` (`zendriver-tools-v1.2.0`), because a repo-wide `v1.2.0` would collide between plugins. Install a tagged release with `zendriver-tools@zendriver-tools-v1.2.0`, or `/tree/zendriver-tools-v1.2.0/zendriver-tools`. The tag is the first segment and resolves in one call, so it never meets R3. Don't use a slash form such as `zendriver-tools/v1.2.0`; it would clash with a branch named `zendriver-tools` (R2).

## 4. What an install records (`plugins.json`)
`source` (the URL, with official names expanded), `source_type` `github`, `ref` (resolved, or null for the default branch), `commit_sha`, `version`, `api_version`, `installed_at`.

## 5. Updates
- The startup check runs at most once a day per source. It reads `raw.githubusercontent.com/<o>/<r>/<ref>/<path>/plugin.toml` (`HEAD` when there is no ref) and suggests `ayder update-plugin <name>` when the version is higher.
- `update-plugin` re-installs from the recorded source, so it follows the same branch or tag.
- A record from before 2.5.12 has no ref. Its update check reads `HEAD`, and its next `update-plugin` installs from the branch its URL names.

## 6. Access and limits
- Calls are unauthenticated unless `GITHUB_TOKEN` is set (GitHub allows 60 API calls an hour without it).
- Each ref candidate is one call, and so is each directory listing. Private repositories need `GITHUB_TOKEN`.
