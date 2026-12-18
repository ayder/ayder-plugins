# ayder-plugins

Official plugin collection for [ayder-cli](https://github.com/ayder/ayder-cli). Each plugin directory is a self-contained, installable unit that extends ayder with additional tools.

## Built-in Plugins

Plugins maintained in this repository:

| Plugin | Description | Dependencies |
|---|---|---|
| [`claude-tools`](claude-tools/README.md) | List local Claude Code sessions and send an authorized task with an optional reply | Claude Code with local peer protocol 1 |
| [`python-tools`](#python-tools) | CST-based Python code editor | `libcst>=1.0` |
| [`venv-tools`](#venv-tools) | Python virtual environment management | none |
| [`zendriver-tools`](#zendriver-tools) | Drive a real Chrome browser (open, navigate, read, screenshot, click, mouse input, type, press keys, eval, console, WebMCP, run scripts, tabs, close) | `zendriver>=0.20.1,<0.21` |

## External Plugins

ayder plugins can be hosted anywhere — any public GitHub repository that contains a valid `plugin.toml` is installable directly:

```bash
ayder plugin install https://github.com/some-user/my-ayder-plugin
ayder plugin install https://github.com/some-org/ayder-tools/tree/main/my-plugin
```

Community-contributed plugins are not listed here. If you're building one, see [README_AYDER_PLUGIN.md](README_AYDER_PLUGIN.md) for the plugin development guide and contract.

---

## Installation

### Install from this repo (GitHub)

Install a plugin directly from a subdirectory of this repository:

```bash
# Install globally (available in every project)
ayder plugin install https://github.com/ayder/ayder-plugins/tree/main/venv-tools

# Install project-locally (only for the current project)
ayder plugin install https://github.com/ayder/ayder-plugins/tree/main/venv-tools --project

# Install a plugin with pip dependencies
ayder plugin install https://github.com/ayder/ayder-plugins/tree/main/python-tools
# → prompts to install libcst if not present; pass --yes to skip the prompt
```

### Install from a local directory

```bash
# Useful during development or for private plugins
ayder plugin install /path/to/my-plugin
ayder plugin install ./venv-tools --project
```

### Force-overwrite an existing install

```bash
ayder plugin install https://github.com/ayder/ayder-plugins/tree/main/venv-tools --force
```

---

## Managing Plugins

The `ayder plugin …` commands need ayder 2.5.12 or later. Older versions use `ayder install-plugin`, `update-plugin`, `uninstall-plugin` and `list-plugins`, which 2.5.x still accepts with a deprecation notice; 2.6.0 removes them. A plugin from this repository can also be named with a version or branch, such as `ayder plugin install zendriver-tools@v1.2.0`; see [docs/PLUGIN_GITHUB_SOURCES.md](docs/PLUGIN_GITHUB_SOURCES.md).

```bash
# List all installed plugins (global and project-local)
ayder plugin list

# Update all plugins to their latest version
ayder plugin update

# Update a specific plugin
ayder plugin update venv-tools

# Remove a plugin
ayder plugin uninstall python-tools
```

---

## Plugin Scopes

**Global** (`~/.ayder/plugins/`) — available in every project on this machine.

**Project-local** (`.ayder/plugins/` in project root) — only available when ayder is run from that project. Use `--project` when installing.

Project-local plugins take precedence over global ones if there are tool name conflicts. A plugin name cannot exist in both scopes simultaneously.

---

## Plugin Reference

### python-tools

Structural Python code editor using Concrete Syntax Tree (CST) via `libcst`. Preserves indentation and comments during transformations.

**Tool:** `python_editor`

```
python_editor(file_path, method, params?)
```

| Parameter | Type | Required | Description |
|---|---|---|---|
| `file_path` | string | yes | Path to the `.py` file |
| `method` | string | yes | One of: `get`, `list_all`, `replace`, `delete`, `rename`, `add_decorator`, `add_import`, `verify` |
| `params` | string (JSON) | no | Method-specific arguments (see below) |

**Method params:**

| Method | `params` JSON |
|---|---|
| `get` | `{"target_name": "MyClass"}` |
| `replace` | `{"target_name": "my_func", "new_code": "def my_func(): ..."}` |
| `delete` | `{"target_name": "old_func"}` |
| `rename` | `{"old_name": "OldName", "new_name": "NewName"}` |
| `add_decorator` | `{"target_name": "my_func", "decorator": "cache"}` |
| `add_import` | `{"module": "os", "name": "path"}` |
| `list_all` / `verify` | `{}` or omit `params` |

Permission: `w` (modifies files).

---

### venv-tools

Create and manage Python virtual environments from within ayder.

**Tools:** `create_virtualenv`, `install_requirements`, `list_virtualenvs`, `activate_virtualenv`, `remove_virtualenv`

| Tool | Description |
|---|---|
| `create_virtualenv` | Create a new venv (default name: `.venv`, default Python: `3.12`) |
| `install_requirements` | Install dependencies from `requirements.txt` or `pyproject.toml` |
| `list_virtualenvs` | List all venvs in the project directory |
| `activate_virtualenv` | Print activation instructions for a venv |
| `remove_virtualenv` | Remove a venv (supports `force=true`) |

Permission: `x` for create/install/remove, `r` for list/activate.

---

### zendriver-tools

Drive a real Chrome browser from ayder: read JavaScript-heavy pages, debug a localhost app, or work on a site you signed in to by hand. One browser with several tabs; macOS and Linux.

**Tools:** `browser_open`, `browser_navigate`, `browser_read`, `browser_screenshot`, `browser_mouse`, `browser_click`, `browser_type`, `browser_press`, `browser_eval`, `browser_console`, `browser_webmcp_list`, `browser_webmcp_call`, `browser_run`, `browser_tabs`, `browser_close`

| Tool | Description |
|---|---|
| `browser_open` | Open an `http`/`https`/`about:blank` URL and wait for load; starts Chrome (headless, throwaway profile by default) and sets its options; `new_tab=true` opens it in a new tab |
| `browser_navigate` | Move the current tab to a URL and wait for load; starts Chrome with the defaults if none is running |
| `browser_read` | Read rendered page text, optionally by CSS selector; `settle` first scrolls through lazy or infinite pages |
| `browser_screenshot` | Save a local PNG of the viewport, whole document or first rendered CSS match and return its path, size and coordinates |
| `browser_mouse` | Send a trusted left or right click, hover or wheel event at a CSS selector or viewport point |
| `browser_click` | Click the first visible element matching a CSS selector; waits for the page it opens |
| `browser_type` | Replace an input field's value (never echoes the value); `submit=true` then presses Enter |
| `browser_press` | Press one real key, with modifiers; editing shortcuts (select all, copy, paste, undo …) work |
| `browser_eval` | Run JavaScript once: an expression or statements, the last value returned as JSON; top-level `await`; `settle` as for `browser_read` |
| `browser_console` | Read the current tab's console messages and uncaught exceptions, each page's under a `--- <url>` line |
| `browser_webmcp_list` | List the WebMCP tools the page exposes |
| `browser_webmcp_call` | Call a page's WebMCP tool |
| `browser_run` | Run a JSON script inline or from a file with `goto`, `click`, `wheel`, `type`, `eval`, `settle`, `screenshot`, `if`, `repeat … until`, `for_each` loops, variables, retries and per-iteration errors |
| `browser_tabs` | List the open tabs (`t1`, `t2`, …), including tabs the page opened; `switch_to` makes one current |
| `browser_close` | Stop the browser; deletes a throwaway profile, keeps a persistent one. `tab` closes one tab |

Results longer than `max_chars` are saved whole to a file in the session scratch directory; `save_to` writes a result to a file of your choosing instead. Limits are defaults you can raise per call (`timeout_seconds` has no upper limit), and each limit message names the parameter to raise.

Every tool acts on the current tab, which is kept in front so that a visible window shows it. If open or navigate reports WebMCP tools, check `browser_webmcp_list()` first. Prefer WebMCP when it can fulfill the user's request.

`browser_screenshot()` saves the visible page at native resolution in session scratch. Try `browser_screenshot(selector="#results")` for a region or `browser_screenshot(full_page=True, max_dim=1600)` for a reduced overview. The [browser skill](zendriver-tools/skills/zendriver-browser/SKILL.md#screenshots) explains how to map PNG pixels to `browser_mouse` coordinates. The image stays local unless you separately send it to a provider with a tool such as `analyze_image`.

Read permission (`r`) covers read, screenshot, console, tabs and WebMCP list. These tools work in safe mode. Open and navigate require `http`, close requires `w`, and click, mouse, type, press, eval, WebMCP call and run require `x`.

**Install (project-local):**

```bash
ayder plugin install ./zendriver-tools --project
```

**Signing in by hand (persistent profile):**

1. `browser_open(url="<login page>", profile="work", headless=false)` — a visible window opens.
2. You sign in in that window yourself. Never ask the agent to type passwords or one-time codes.
3. `browser_close()`.
4. Later, reopen with `browser_open(url=..., profile="work")` to reuse the session. On a signed-in profile, the agent asks you before submitting forms, sending messages, buying, or deleting anything.

**License:** this plugin is AGPL-3.0 (matching zendriver); it carries its own `LICENSE` and is not distributed with ayder-cli, which stays MIT.

---

## Contributing a New Plugin

See [README_AYDER_PLUGIN.md](README_AYDER_PLUGIN.md) for the full plugin development guide.

## Versioning

Each plugin's `version` in its `plugin.toml` follows [semantic versioning](https://semver.org/):

- **PATCH** (1.0.0 → 1.0.1): a bug fix. Tool names, parameters and results stay the same.
- **MINOR** (1.0.0 → 1.1.0): an addition, such as a new tool, a new parameter or a changed default. Existing calls keep working.
- **MAJOR** (1.0.0 → 2.0.0): a tool or parameter is removed or renamed, or a call that used to work now fails.

Any change to a plugin's files bumps its version in the same pull request. Changes only under its `tests/` directory are the exception. ayder compares the installed version with the version at the plugin's source to tell users an update is available.

The check compares your branch with `origin/main`, counting uncommitted edits. Set `AYDER_PLUGINS_BASE` to compare with another ref:

```bash
uv run --no-project --with pytest python -m pytest tests -q
```
