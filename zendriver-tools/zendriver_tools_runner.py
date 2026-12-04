"""F2, browser_run's script runner (spec §4): validation and execution of a
JSON step script.

The module imports nothing from ayder_cli (§4.7): browser_run in
browser_tools.py adapts it to ayder's results and paths.

This part: validation (§4.4). The whole script is checked before anything
runs, and every problem is reported in one error, one line per problem with
its step path and name.
"""
import copy
import math
import re

import zendriver_tools_keys as zkeys
import zendriver_tools_settle as zsettle
import zendriver_tools_validation as v

ACTIONS = ("goto", "wait_for", "eval", "read", "click", "type", "press",
           "settle", "webmcp_call", "for_each", "if", "repeat", "sleep",
           "webmcp_list", "screenshot")
COMMON = ("as", "name", "timeout_seconds", "retries", "retry_delay_seconds")
NAVIGATING = ("click", "type", "press", "webmcp_call")
# The keys an action takes besides its own and the common ones.
EXTRA = {
    "type": ("value", "submit"),
    "press": ("selector", "modifiers", "commands"),
    "webmcp_call": ("arguments", "frame_id"),
    "for_each": ("steps", "on_error"),
    "if": ("then", "else"),
    "repeat": ("until", "max_iterations", "on_error"),
    "screenshot": ("full_page", "selector", "overwrite"),
}
CONTAINERS = ("for_each", "if", "repeat")
# The keys whose string values take ${…} (§4.3); arguments are walked.
SUBSTITUTED = ("goto", "wait_for", "read", "click", "type", "value", "press",
               "selector")
TOP_KEYS = ("steps", "result", "max_nesting")
DEFAULT_MAX_NESTING = 3

IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# A property path: a name, then .name or [index] parts.
PATH = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*|\[\d+\])*$")
PLACEHOLDER = re.compile(r"\$\{([^}]*)\}")
# ${name…} inside a script: the leading name, for the vars check (U6).
SCRIPT_PLACEHOLDER = re.compile(r"\$\{\s*([A-Za-z_][A-Za-z0-9_]*)")


class ScriptInvalid(v.ValidationError):
    """The script has problems; the message lists every one."""

    def __init__(self, problems):
        self.problems = problems
        count = len(problems)
        super().__init__(
            f"the script is not valid ({count} problem"
            f"{'' if count == 1 else 's'}):\n" + "\n".join(problems))


def _number(value):
    return (not isinstance(value, bool) and isinstance(value, (int, float))
            and math.isfinite(value))


def _integer(value):
    return not isinstance(value, bool) and isinstance(value, int)


def _script_text(value):
    """A script given as a string, or as an array of lines joined with \\n;
    None when it is neither."""
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(x, str) for x in value):
        return "\n".join(value)
    return None


class _Checker:
    def __init__(self, max_nesting):
        self.max_nesting = max_nesting
        self.problems = []
        # (name, path, loop path) for every as; loop item names apart.
        self.stored = []
        self.items = []
        self.scripts = []      # (where, text) of eval, if and until
        self.literal_urls = []

    def problem(self, where, message):
        self.problems.append(f"{where}: {message}")

    def steps(self, steps, path, level, loops):
        if not isinstance(steps, list):
            self.problem(path, "must be a list of steps")
            return
        if not steps:
            self.problem(path, "has no steps")
        for i, step in enumerate(steps):
            self.step(step, f"{path}[{i}]", level, loops)

    def step(self, step, path, level, loops):
        if not isinstance(step, dict):
            self.problem(path, "a step must be an object")
            return
        name = step.get("name")
        where = path
        if isinstance(name, str):
            where = f"{path} ({name})"
        elif name is not None:
            self.problem(path, "name must be a string")
        actions = [k for k in step if k in ACTIONS]
        unknown = [k for k in step if k not in ACTIONS and k not in COMMON
                   and k != "navigation_start_seconds"
                   and k not in {x for e in EXTRA.values() for x in e}]
        if not actions:
            if unknown:
                for k in unknown:
                    self.problem(where, f'unknown action "{k}"')
            else:
                self.problem(where, "no action; a step needs one of: "
                             + ", ".join(ACTIONS))
            return
        if len(actions) > 1:
            self.problem(where, "two or more actions in one step: "
                         + ", ".join(actions))
            return
        action = actions[0]
        allowed = set(COMMON) | {action} | set(EXTRA.get(action, ()))
        if action in NAVIGATING:
            allowed.add("navigation_start_seconds")
        for k in step:
            if k not in allowed:
                self.problem(where, f'unknown key "{k}" for {action}')
        self.common(step, where, action, path, loops)
        getattr(self, "a_" + action)(step, step[action], where, path, level,
                                     loops)

    def common(self, step, where, action, path, loops):
        t = step.get("timeout_seconds")
        if "timeout_seconds" in step and not (_number(t) and t >= 1):
            self.problem(where, "timeout_seconds must be a number of 1 or "
                         "more (default 30, no upper limit)")
        r = step.get("retries")
        if "retries" in step and not (_integer(r) and r >= 0):
            self.problem(where, "retries must be an integer of 0 or more "
                         "(default 0)")
        d = step.get("retry_delay_seconds")
        if "retry_delay_seconds" in step and not (_number(d) and d >= 0):
            self.problem(where, "retry_delay_seconds must be a number of 0 "
                         "or more (default 1)")
        n = step.get("navigation_start_seconds")
        if "navigation_start_seconds" in step and not (_number(n) and n >= 0):
            self.problem(where, "navigation_start_seconds must be a number "
                         "of 0 or more (default 0.3)")
        if "as" in step:
            a = step["as"]
            if not isinstance(a, str) or not IDENTIFIER.match(a):
                self.problem(where, "as must be a plain identifier (letters, "
                             "digits and _, not starting with a digit)")
            elif action == "for_each":
                self.items.append((a, where, tuple(loops)))
            else:
                self.stored.append((a, where, tuple(loops)))

    def placeholders(self, value, where, key):
        """Every ${…} in a substituted string must hold a property path."""
        for inner in PLACEHOLDER.findall(value):
            if not PATH.match(inner.strip()):
                self.problem(where, f"{key}: ${{{inner}}} is not a variable "
                             "name or property path (such as item.url or "
                             "plan.selected[0].url)")

    def string(self, step, key, where, required=True, empty_ok=False):
        value = step.get(key)
        if value is None and not required and key not in step:
            return None
        if not isinstance(value, str) or (not empty_ok and not value):
            self.problem(where, f"{key} must be a non-empty string")
            return None
        if key in SUBSTITUTED:
            self.placeholders(value, where, key)
        return value

    def script(self, value, where, key):
        text = _script_text(value)
        if text is None or not text.strip():
            self.problem(where, f"{key} must be a script: a string, or an "
                         "array of lines")
            return None
        self.scripts.append((where, key, text))
        return text

    # -- actions --------------------------------------------------------

    def a_goto(self, step, value, where, *_):
        url = self.string(step, "goto", where)
        if url is not None and "${" not in url:
            if not (url.startswith(("http://", "https://"))
                    or url == "about:blank"):
                self.problem(where, "goto must be an http:// or https:// "
                             "URL, or about:blank")

    def a_wait_for(self, step, value, where, *_):
        self.string(step, "wait_for", where)

    def a_eval(self, step, value, where, *_):
        self.script(value, where, "eval")

    def a_read(self, step, value, where, *_):
        if value is not None:
            self.string(step, "read", where)

    def a_click(self, step, value, where, *_):
        self.string(step, "click", where)

    def a_type(self, step, value, where, *_):
        self.string(step, "type", where)
        if not isinstance(step.get("value"), str):
            self.problem(where, "value is required and must be a string")
        else:
            self.placeholders(step["value"], where, "value")
        if "submit" in step and not isinstance(step["submit"], bool):
            self.problem(where, "submit must be true or false")

    def a_press(self, step, value, where, *_):
        key = self.string(step, "press", where)
        if key is not None and "${" not in key:
            try:
                zkeys.resolve_key(key)
            except zkeys.InvalidKey as e:
                self.problem(where, str(e))
        if "selector" in step:
            self.string(step, "selector", where)
        try:
            if "modifiers" in step:
                zkeys.modifier_mask(step["modifiers"])
            if "commands" in step:
                zkeys.check_commands(step["commands"])
        except zkeys.InvalidKey as e:
            self.problem(where, str(e))

    def a_settle(self, step, value, where, *_):
        if value is False:
            self.problem(where, "settle must be true or an options object")
            return
        try:
            zsettle.check_settle(value)
        except v.ValidationError as e:
            self.problem(where, str(e))

    def a_webmcp_call(self, step, value, where, *_):
        self.string(step, "webmcp_call", where)
        if "arguments" in step:
            if not isinstance(step["arguments"], dict):
                self.problem(where, "arguments must be a JSON object")
            else:
                self.argument_strings(step["arguments"], where)
        if "frame_id" in step and not isinstance(step["frame_id"], str):
            self.problem(where, "frame_id must be a string")

    def argument_strings(self, value, where):
        if isinstance(value, str):
            self.placeholders(value, where, "arguments")
        elif isinstance(value, dict):
            for x in value.values():
                self.argument_strings(x, where)
        elif isinstance(value, list):
            for x in value:
                self.argument_strings(x, where)

    def on_error(self, step, where):
        if "on_error" in step and step["on_error"] not in ("stop", "continue"):
            self.problem(where, 'on_error must be "stop" or "continue"')

    def nested(self, where, path, level):
        if level > self.max_nesting:
            self.problem(path, f"nesting is {level} levels; max_nesting is "
                         f"{self.max_nesting}. Set \"max_nesting\" at the top "
                         "of the script to allow more.")
            return False
        return True

    def a_for_each(self, step, value, where, path, level, loops):
        if isinstance(value, str):
            if not PATH.match(value.strip()):
                self.problem(where, "for_each must be a variable name or "
                             "property path, or a list")
        elif not isinstance(value, list):
            self.problem(where, "for_each must be a variable name or "
                         "property path, or a list")
        if "as" not in step:
            self.problem(where, "for_each needs as, the name of the current "
                         "item")
        if "steps" not in step:
            self.problem(where, "for_each needs steps")
        self.on_error(step, where)
        if "steps" in step and self.nested(where, path, level + 1):
            self.steps(step["steps"], f"{path}.steps", level + 1,
                       loops + [path])

    def a_if(self, step, value, where, path, level, loops):
        self.script(value, where, "if")
        if "then" not in step:
            self.problem(where, "if needs then")
        if not self.nested(where, path, level + 1):
            return
        if "then" in step:
            self.steps(step["then"], f"{path}.then", level + 1, loops)
        if "else" in step:
            self.steps(step["else"], f"{path}.else", level + 1, loops)

    def a_repeat(self, step, value, where, path, level, loops):
        if "until" not in step:
            self.problem(where, "repeat needs until")
        else:
            self.script(step["until"], where, "until")
        m = step.get("max_iterations")
        if "max_iterations" in step and not (_integer(m) and m >= 1):
            self.problem(where, "max_iterations must be an integer of 1 or "
                         "more (default 100)")
        self.on_error(step, where)
        if self.nested(where, path, level + 1):
            self.steps(value, f"{path}.repeat", level + 1, loops + [path])

    def a_sleep(self, step, value, where, *_):
        if not (_number(value) and value >= 0):
            self.problem(where, "sleep must be a number of seconds, 0 or more")

    def a_webmcp_list(self, step, value, where, *_):
        if value is not True:
            self.problem(where, "webmcp_list must be true")

    def a_screenshot(self, step, value, where, *_):
        if value is not None:
            self.string(step, "screenshot", where)
        if "selector" in step:
            self.string(step, "selector", where)
        for key in ("full_page", "overwrite"):
            if key in step and not isinstance(step[key], bool):
                self.problem(where, f"{key} must be true or false")
        if step.get("full_page") is True and "selector" in step:
            self.problem(where, "full_page and selector cannot be combined")

    # -- the whole script -----------------------------------------------

    def names(self, result):
        stored_names = {n for n, _, _ in self.stored}
        item_names = {n for n, _, _ in self.items}
        for name, where, loops in self.items:
            if name in stored_names:
                self.problem(where, f'as "{name}" names this loop\'s item and '
                             "another step's result; use another name")
        by_name = {}
        for name, where, loops in self.stored:
            by_name.setdefault(name, []).append((where, loops))
        for name, uses in by_name.items():
            inside = {bool(loops) for _, loops in uses}
            if len(inside) > 1:
                where = next(w for w, loops in uses if loops)
                self.problem(where, f'as "{name}" is used both inside and '
                             "outside a loop; use another name")
            else:
                loop_sets = {loops[-1] for _, loops in uses if loops}
                if len(loop_sets) > 1:
                    self.problem(uses[1][0], f'as "{name}" is used in two '
                                 "different loops; use another name")
        known = stored_names | item_names
        for where, key, text in self.scripts:
            for name in SCRIPT_PLACEHOLDER.findall(text):
                if name in known:
                    self.problem(where, f"{key}: ${{{name}…}} is text "
                                 f"substitution; use vars.{name} inside "
                                 f"{key} scripts")
        if result is not None and result not in stored_names:
            self.problem("result", f'result "{result}" names no step\'s as')


def validate(script):
    """Check a script (a dict). Returns a normalised copy, with eval, if and
    until scripts given as lines joined with \\n. Raises ScriptInvalid
    listing every problem."""
    if not isinstance(script, dict):
        raise ScriptInvalid(["script: must be a JSON object with steps"])
    problems = []
    for k in script:
        if k not in TOP_KEYS:
            problems.append(f'script: unknown key "{k}" (the keys are '
                            f'{", ".join(TOP_KEYS)})')
    max_nesting = script.get("max_nesting", DEFAULT_MAX_NESTING)
    if not (_integer(max_nesting) and max_nesting >= 1):
        problems.append("max_nesting: must be an integer of 1 or more "
                        f"(default {DEFAULT_MAX_NESTING})")
        max_nesting = DEFAULT_MAX_NESTING
    result = script.get("result")
    if "result" in script and not isinstance(result, str):
        problems.append("result: must be the as name of a step")
        result = None
    checker = _Checker(max_nesting)
    checker.problems = problems
    if "steps" not in script:
        problems.append("script: steps is required")
    else:
        checker.steps(script["steps"], "steps", 0, [])
    checker.names(result)
    if problems:
        raise ScriptInvalid(problems)
    return _normalise(copy.deepcopy(script))


def _normalise(script):
    def walk(steps):
        for step in steps:
            for key in ("eval", "if", "until"):
                if key in step and isinstance(step[key], list) and (
                        key != "if" or "then" in step):
                    step[key] = "\n".join(step[key])
            for key in ("steps", "then", "else"):
                if key in step:
                    walk(step[key])
            if isinstance(step.get("repeat"), list):
                walk(step["repeat"])
    walk(script["steps"])
    return script
