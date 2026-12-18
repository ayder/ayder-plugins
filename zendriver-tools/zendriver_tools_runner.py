"""F2, browser_run's script runner (spec §4): validation and execution of a
JSON step script.

The module imports nothing from ayder_cli (§4.7): browser_run in
browser_tools.py adapts it to ayder's results and paths.

Parts:
- validation (§4.4): the whole script is checked before anything runs, and
  every problem is reported in one error, one line per problem with its
  step path and name;
- variables (§4.3, D46): Variables;
- execution (§4.3–4.5): Runner, over zendriver_tools_actions. A step
  failure is a value (StepFailed, caught by the loops and the run), never a
  crash of the call; the run's own deadline is enforced here.
"""
import copy
import difflib
import json
import math
import re

import asyncio
import time
import urllib.parse

import zendriver_tools_actions as actions
import zendriver_tools_browser as zb
import zendriver_tools_keys as zkeys
import zendriver_tools_mouse as mouse
import zendriver_tools_settle as zsettle
import zendriver_tools_state as state
import zendriver_tools_validation as v

ACTIONS = ("goto", "wait_for", "eval", "read", "click", "type", "press",
           "settle", "webmcp_call", "for_each", "if", "repeat", "sleep",
           "webmcp_list", "screenshot", "switch_tab", "wheel")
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
               "selector", "screenshot", "switch_tab")
# What switch_tab takes (D52; advice-4 D): a literal is checked before the
# run, a ${…} value when the step runs.
TAB_TARGET = re.compile(r"^(?:newest|opener|t[1-9][0-9]*)$")
TOP_KEYS = ("steps", "result", "max_nesting")
DEFAULT_MAX_NESTING = 3

IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# A property path: a name, then .name or [index] parts.
PATH = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*|\[\d+\])*$")
PLACEHOLDER = re.compile(r"\$\{([^}]*)\}")
# Scanning a substituted string: $${ is a literal ${ (D47, L2); otherwise a
# placeholder.
_TOKEN = re.compile(r"\$\$\{|\$\{([^}]*)\}")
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
        # (name, where, loop paths, if branches) for every as; loop item
        # names apart. The branches are (if path, "then" or "else") pairs.
        self.stored = []
        self.items = []
        self.branches = []
        self.scripts = []      # (where, key, text) of eval, if and until
        # (where, what, name, enclosing loops' item names, position) read
        # through ${…} or as a for_each source.
        self.references = []
        self.item_stack = []   # the item names of the loops around a step
        # Script order (L8): each step's position, counted as steps are
        # entered; a stored name is set once its step and the steps inside
        # it are done.
        self.wheels = 0  # count actions visited, including unchosen branches
        self.position = 0
        self.set_at = {}       # name -> the earliest position it is set
        self.item_set_at = {}  # item name -> the earliest end of its loop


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
        self.position += 1
        try:
            self._step(step, path, level, loops)
        finally:
            a = step.get("as")
            if isinstance(a, str) and IDENTIFIER.match(a):
                done = self.position + 0.5
                if "for_each" in step:
                    self.item_set_at[a] = min(
                        self.item_set_at.get(a, done), done)
                else:
                    self.set_at[a] = min(self.set_at.get(a, done), done)

    def _step(self, step, path, level, loops):
        name = step.get("name")
        where = path
        if isinstance(name, str):
            where = f"{path} ({name})"
        elif name is not None:
            self.problem(path, "name must be a string")
        actions = [k for k in step if k in ACTIONS]
        unknown = [k for k in step if k not in ACTIONS and k not in KEYS]
        if not actions:
            for k in unknown:
                self.problem(where, _unknown(k))
            if not unknown or all(_closest(k, ACTIONS) is None
                                  and _closest(k, KEYS) is not None
                                  for k in unknown):
                self.problem(where, "no action; a step needs one of: "
                             + ", ".join(ACTIONS))
            # Its as still counts, so result and ${…} get no false problem.
            if isinstance(step.get("as"), str) and IDENTIFIER.match(
                    step["as"]):
                self.stored.append((step["as"], where, tuple(loops),
                                    tuple(self.branches)))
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
                near = _closest(k, sorted(allowed - {action}))
                hint = f"; did you mean {near}?" if near else ""
                self.problem(where, f'unknown key "{k}" for {action}{hint}')
        self.common(step, where, action, path, loops)
        wheels_before = self.wheels
        getattr(self, "a_" + action)(step, step[action], where, path, level,
                                     loops)

        # Count only real steps visited by the recursive checker, never data
        # such as an argument object with a key named "wheel".
        if self.wheels > wheels_before and step.get("retries"):
            self.problem(where, "retries could replay wheel input, retry an observation instead")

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
                self.items.append((a, where, path, tuple(loops)))
            else:
                self.stored.append((a, where, tuple(loops),
                                    tuple(self.branches)))

    def placeholders(self, value, where, key):
        """Every ${…} in a substituted string must hold a property path."""
        for m in _TOKEN.finditer(value):
            if m.group(0) == "$${":
                continue
            inner = m.group(1)
            if not PATH.match(inner.strip()):
                self.problem(where, f"{key}: ${{{inner}}} is not a variable "
                             "name or property path (such as item.url or "
                             "plan.selected[0].url)")
            else:
                self.references.append(
                    (where, f"{key}: ${{{inner}}}", _root(inner.strip()),
                     tuple(self.item_stack), self.position))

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

    def a_wheel(self, step, value, where, *_):
        self.wheels += 1
        if "retry_delay_seconds" in step:
            self.problem(where, "wheel does not accept retry_delay_seconds")
        deferred = set()
        if isinstance(value, dict):
            for key, field in value.items():
                if isinstance(field, str):
                    if key == "selector":
                        self.placeholders(field, where, "wheel.selector")
                    elif PLACEHOLDER.fullmatch(field):
                        self.placeholders(field, where, "wheel." + key)
                        deferred.add(key)
        try:
            mouse.validate("wheel", value, deferred=deferred)
        except v.ValidationError as e:
            self.problem(where, f"wheel: {e}")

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
        try:
            options = zsettle.check_settle(value)
        except v.ValidationError as e:
            self.problem(where, str(e))
            return
        if options is None:     # false, or a "false" string
            self.problem(where, "settle must be true or an options object")
            return
        if isinstance(options.get("selector"), str):
            self.placeholders(options["selector"], where, "settle.selector")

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
        """Report the first level past max_nesting; the steps below are
        still checked, so every problem is in the one error (D47, L3)."""
        if level == self.max_nesting + 1:
            self.problem(path, f"nesting is {level} levels; max_nesting is "
                         f"{self.max_nesting}. Set \"max_nesting\" at the top "
                         "of the script to allow more.")
        return True

    def a_for_each(self, step, value, where, path, level, loops):
        if isinstance(value, str):
            if not PATH.match(value.strip()):
                self.problem(where, "for_each must be a variable name or "
                             "property path, or a list")
            else:
                self.references.append((where, f'for_each "{value}"',
                                        _root(value.strip()),
                                        tuple(self.item_stack),
                                        self.position))
        elif isinstance(value, list):
            self.list_strings(value, where)
        else:
            self.problem(where, "for_each must be a variable name or "
                         "property path, or a list")
        if "as" not in step:
            self.problem(where, "for_each needs as, the name of the current "
                         "item")
        if "steps" not in step:
            self.problem(where, "for_each needs steps")
        self.on_error(step, where)
        if "steps" in step and self.nested(where, path, level + 1):
            self.item_stack.append(step.get("as"))
            self.steps(step["steps"], f"{path}.steps", level + 1,
                       loops + [path])
            self.item_stack.pop()

    def list_strings(self, value, where):
        """The strings of a literal for_each list take ${…} (D47)."""
        if isinstance(value, str):
            self.placeholders(value, where, "for_each")
        elif isinstance(value, dict):
            for x in value.values():
                self.list_strings(x, where)
        elif isinstance(value, list):
            for x in value:
                self.list_strings(x, where)

    def a_if(self, step, value, where, path, level, loops):
        self.script(value, where, "if")
        if "then" not in step:
            self.problem(where, "if needs then")
        if not self.nested(where, path, level + 1):
            return
        for branch in ("then", "else"):
            if branch in step:
                self.branches.append((path, branch))
                self.steps(step[branch], f"{path}.{branch}", level + 1, loops)
                self.branches.pop()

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

    def a_switch_tab(self, step, value, where, *_):
        target = self.string(step, "switch_tab", where)
        if (target is not None and "${" not in target
                and not TAB_TARGET.match(target)):
            near = _closest(target, ["newest", "opener"])
            hint = f'; did you mean "{near}"?' if near else ""
            self.problem(where, 'switch_tab must be "newest", "opener" or a '
                         f'tab id such as "t3"{hint}')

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
        """The naming rules (D46, D47) and the known-names rule."""
        stored_names = {n for n, *_ in self.stored}
        item_names = {n for n, *_ in self.items}
        # One home per stored name; set again within it is fine.
        homes = {}
        for name, where, loops, _branches in self.stored:
            home = loops[-1] if loops else None
            if name not in homes:
                homes[name] = home
            elif homes[name] != home:
                if homes[name] is None or home is None:
                    self.problem(where, f'as "{name}" is used both inside '
                                 "and outside a loop; use another name")
                else:
                    self.problem(where, f'as "{name}" is used in two '
                                 "different loops; use another name")
                homes[name] = home   # report each further home once
        for i, (name, where, own, enclosing) in enumerate(self.items):
            if name in stored_names:
                self.problem(where, f'as "{name}" names this loop\'s item and '
                             "another step's result; use another name")
            for other, _w, other_own, _e in self.items[:i]:
                if other == name and other_own in enclosing:
                    self.problem(where, f'as "{name}" names the item of a '
                                 "loop inside a loop with the same item name; "
                                 "use another name")
                    break
        for where, what, name, enclosing, position in self.references:
            if name in enclosing:
                continue
            if name in stored_names:
                if self.set_at.get(name, position) >= position:
                    self.problem(where, f"{what}: {name} is read before any "
                                 "step sets it; move the step with as "
                                 f'"{name}" before this one')
                continue
            if name in item_names:
                # After its loop, the item name is the list of its items
                # (D53).
                if self.item_set_at.get(name, position) >= position:
                    self.problem(where, f"{what}: {name} is the item of a "
                                 "loop that has not run yet here; move this "
                                 f'step after the for_each with as "{name}"')
            else:
                self.problem(where, f"{what}: {name} is not the as name of "
                             "any step or loop")
        known = stored_names | item_names
        for where, key, text in self.scripts:
            for name in SCRIPT_PLACEHOLDER.findall(text):
                if name in known:
                    self.problem(where, f"{key}: ${{{name}…}} is text "
                                 f"substitution; use vars.{name} inside "
                                 f"{key} scripts, or rename the script's own "
                                 "variable")
        if (result is not None and result not in stored_names
                and result not in item_names):
            self.problem("result", f'result "{result}" names no step\'s as')


KEYS = (set(COMMON) | {"navigation_start_seconds"}
        | {x for e in EXTRA.values() for x in e})


def _loose(step):
    """A switch_tab to "opener" or an id does not hold the run's tab
    (D52): a popup closing during it, or just before it, cannot fail it."""
    target = step.get("switch_tab")
    return isinstance(target, str) and target != "newest"


def _closest(word, choices):
    found = difflib.get_close_matches(word, list(choices), n=1, cutoff=0.6)
    return found[0] if found else None


def _similarity(a, b):
    return difflib.SequenceMatcher(None, a, b).ratio()


def _unknown(key):
    """An unknown key in a step with no action: called an action, unless it
    is closer to a key (D47, L4)."""
    action = _closest(key, ACTIONS)
    other = _closest(key, sorted(KEYS))
    if other is not None and (action is None or _similarity(key, other)
                              > _similarity(key, action)):
        return f'unknown key "{key}"; did you mean {other}?'
    hint = f"; did you mean {action}?" if action else ""
    return f'unknown action "{key}"{hint}'


def _root(path):
    return re.match(r"[A-Za-z_][A-Za-z0-9_]*", path).group(0)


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


# -- variables (§4.3, D46) ----------------------------------------------------

class VariableError(Exception):
    """A ${…} or for_each source that cannot be read; the message is the
    step's failure."""


_PART = re.compile(r"\.([A-Za-z_][A-Za-z0-9_]*)|\[(\d+)\]")


def _kind(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "a boolean"
    if isinstance(value, (int, float)):
        return "a number"
    if isinstance(value, str):
        return "a string"
    if isinstance(value, list):
        return "a list"
    return "an object"


def follow(value, root, rest):
    """The value at `root` + `rest` (".a[0].b"), starting from `value`.
    Raises VariableError naming the path and where it stops."""
    so_far = root
    for m in _PART.finditer(rest):
        key, index = m.group(1), m.group(2)
        if key is not None:
            if not isinstance(value, dict):
                raise VariableError(f"{so_far}.{key} does not exist: "
                                    f"{so_far} is {_kind(value)}")
            if key not in value:
                raise VariableError(f"{so_far}.{key} does not exist: "
                                    f"{so_far} has no property {key!r}")
            value = value[key]
            so_far += "." + key
        else:
            i = int(index)
            if not isinstance(value, list):
                raise VariableError(f"{so_far}[{i}] does not exist: "
                                    f"{so_far} is {_kind(value)}")
            if i >= len(value):
                raise VariableError(
                    f"{so_far}[{i}] does not exist: {so_far} has "
                    f"{len(value)} item{'' if len(value) == 1 else 's'}")
            value = value[i]
            so_far += f"[{i}]"
    return value


def script_names(script):
    """What D46 needs to know of a validated script: every stored name in
    script order, each loop's item name, and the names each loop collects
    (its own and those of the loops inside it). Loops are keyed by step
    path."""
    stored, items, collected = [], {}, {}

    def walk(steps, path, loops):
        for i, step in enumerate(steps):
            here = f"{path}[{i}]"
            if "for_each" in step:
                # The item name has the loop as its home (D53): after the
                # loop it is the list of items, which enclosing loops collect.
                item = step["as"]
                items[here] = item
                if item not in stored:
                    stored.append(item)
                for loop in loops:
                    if item not in collected[loop]:
                        collected[loop].append(item)
                collected[here] = []
                walk(step["steps"], f"{here}.steps", loops + [here])
            else:
                if "as" in step and step["as"] not in stored:
                    stored.append(step["as"])
                    for loop in loops:
                        collected[loop].append(step["as"])
                if "repeat" in step:
                    collected[here] = []
                    walk(step["repeat"], f"{here}.repeat", loops + [here])
                for branch in ("then", "else"):
                    if branch in step:
                        walk(step[branch], f"{here}.{branch}", loops)
    walk(script["steps"], "steps", [])
    return stored, items, collected


class _Frame:
    """One running loop: the current iteration's values and the lists of
    the finished iterations."""

    def __init__(self, path, collected, item_name):
        self.path = path
        self.collected = collected
        self.item_name = item_name
        self.item = None
        self.index = -1
        self.current = {}
        self.lists = {name: [] for name in collected}
        if item_name is not None:
            # The items of the finished iterations (D53).
            self.lists[item_name] = []
        # While a repeat's until runs: whether the iteration that just
        # finished is discarded (it counts in `lists`, review L6), else None.
        self.finishing = None


class Variables:
    """The run's variables under D46. A name lives at its home: the top
    level, or the innermost loop around the step that sets it. Inside that
    loop it is the current iteration's value; once the loop ends, the loop
    stores the list of its iterations' values at its own home."""

    def __init__(self, script):
        self.stored, self.items, self.collected = script_names(script)
        self.item_names = set(self.items.values())
        self.top = {}
        self.frames = []

    # -- loops --

    def enter_loop(self, path):
        frame = _Frame(path, self.collected[path], self.items.get(path))
        self.frames.append(frame)
        return frame

    def begin_iteration(self, frame, index, item=None):
        frame.index = index
        frame.item = item
        frame.current = {}

    def end_iteration(self, frame, discard=False):
        """Add the iteration's values to the lists: null for a name it did
        not set, and null for every name when it is discarded (on_error
        continue, M7)."""
        for name in frame.collected:
            frame.lists[name].append(
                None if discard else frame.current.get(name))
        if frame.item_name is not None:
            # A failed iteration keeps its item, so errors map to items
            # (D53).
            frame.lists[frame.item_name].append(frame.item)
        frame.current = {}

    def exit_loop(self, frame):
        assert self.frames[-1] is frame
        self.frames.pop()
        home = self.frames[-1].current if self.frames else self.top
        for name in frame.collected:
            home[name] = frame.lists[name]
        if frame.item_name is not None:
            # After the loop, its item name is the list of its items; a
            # later sibling loop with the same name replaces it (D53).
            home[frame.item_name] = frame.lists[frame.item_name]

    def iteration(self):
        """The running loops' indexes, outermost first; None outside."""
        return [f.index for f in self.frames] or None

    # -- values --

    def home(self):
        """The values a step stores into here: the current iteration's, or
        the top level's."""
        return self.frames[-1].current if self.frames else self.top

    def set(self, name, value):
        self.home()[name] = value

    def get(self, name):
        # The innermost running loop that collects the name holds it: only
        # this iteration's value counts, never an older one (no carry-over,
        # and nothing from an earlier attempt of a retried loop).
        for frame in reversed(self.frames):
            if frame.item_name == name:
                return frame.item
            if name in frame.collected:
                if name in frame.current:
                    return frame.current[name]
                raise VariableError(f"{name} is not set in this iteration")
        if name in self.top:
            return self.top[name]
        if name in self.item_names:
            raise VariableError(f"{name} is not set yet: it is a loop's "
                                "item, set once that loop has run")
        raise VariableError(f"{name} is not set; no step has stored it yet")

    def read(self, expression):
        """The value of a name or property path such as plan.selected[0]."""
        expression = expression.strip()
        root = _root(expression)
        return follow(self.get(root), root, expression[len(root):])

    def vars_object(self):
        """`vars` for eval, if and until: every name set and visible here."""
        held = [set(f.collected) for f in self.frames]

        def visible(name, level):
            return not any(name in s for s in held[level:])
        merged = {k: v for k, v in self.top.items() if visible(k, 0)}
        for level, frame in enumerate(self.frames):
            merged.update({k: v for k, v in frame.current.items()
                           if visible(k, level + 1)})
            if frame.item_name is not None:
                merged[frame.item_name] = frame.item
        return merged

    def lists_object(self):
        """`lists`: for the names the running loops collect, the values of
        their finished iterations; in a repeat's until, the iteration that
        just finished included."""
        merged = {}
        for frame in self.frames:
            for name, values in frame.lists.items():
                values = list(values)
                if frame.finishing is not None:
                    values.append(None if frame.finishing
                                  else frame.current.get(name))
                merged[name] = values
        return merged

    def output(self):
        """The output's vars: every stored name, loop item names included
        (D53), null when never set."""
        return {name: self.top.get(name) for name in self.stored}

    # -- substitution (§4.3, U7) --

    def substitute(self, text):
        """Replace every ${…} in a string: a string value as is, any other
        value as its JSON."""
        def one(m):
            if m.group(0) == "$${":
                return "${"    # a literal ${ (D47, L2)
            value = self.read(m.group(1))
            if isinstance(value, str):
                return value
            return json.dumps(value, ensure_ascii=False)
        return _TOKEN.sub(one, text)

    def substitute_arguments(self, value):
        """Substitution in every string inside webmcp_call arguments; a
        string that is exactly one ${…} takes the value with its type."""
        if isinstance(value, str):
            m = PLACEHOLDER.fullmatch(value)
            if m is not None:
                return copy.deepcopy(self.read(m.group(1)))
            return self.substitute(value)
        if isinstance(value, dict):
            return {k: self.substitute_arguments(x) for k, x in value.items()}
        if isinstance(value, list):
            return [self.substitute_arguments(x) for x in value]
        return value


# -- execution (§4.3–4.5) -----------------------------------------------------

DEFAULT_STEP_TIMEOUT = 30
DEFAULT_MAX_ITERATIONS = 100
DEFAULT_RETRY_DELAY = 1
_NAMES_VARS = re.compile(r"\bvars\b")
_NAMES_LISTS = re.compile(r"\blists\b")


class StepFailed(Exception):
    """A step failed. `error` is the output's error object. `ends` says what
    the failure ends beyond the step, which no loop or retry inside it
    absorbs:
    - "run": the run's deadline;
    - "browser": Chrome is no longer running (D49);
    - a container's step path: that container's deadline (review M1). The
      container then fails as an ordinary step.
    None for an ordinary failure."""

    def __init__(self, error, ends=None):
        super().__init__(error["message"])
        self.error = error
        self.ends = ends

    @property
    def ends_run(self):
        return self.ends in ("run", "browser")


class _BrowserLost(Exception):
    """Chrome stopped while a step waited (sleep)."""


def _lost_browser():
    """Chrome's exit code when the browser the run uses has exited; None
    while it runs or when none was started."""
    return state.browser_exit_code()


# How long a driver error waits for Chrome's exit to show: a killed Chrome
# drops its connection before its process can be seen to have exited.
LOST_BROWSER_WAIT = 1.0


async def _lost_browser_after(exc):
    """_lost_browser() after a step failed with `exc`. A lost connection may
    be the first sign of a Chrome that stopped, so after one it waits up to
    LOST_BROWSER_WAIT for the exit; any other failure does not wait (review
    N4)."""
    code = _lost_browser()
    lost = actions.lost_connection(exc)
    if code is not None or state.browser is None or not lost:
        return code
    end = time.monotonic() + LOST_BROWSER_WAIT
    while time.monotonic() < end:
        await asyncio.sleep(0.05)
        code = _lost_browser()
        if code is not None:
            return code
    return None


def _n(number):
    return int(number) if float(number).is_integer() else number


def _truthy(value):
    """JavaScript truthiness of a JSON value."""
    if value is None or value is False:
        return False
    if value is True:
        return True
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value != ""
    return True


def _message(exc):
    """A step failure's message from an exception."""
    if isinstance(exc, (actions.ActionError, VariableError)):
        return str(exc)
    if type(exc).__name__ == "ProtocolException":
        return actions._protocol_message(exc)
    text = str(exc).strip()
    return text or f"{type(exc).__name__} (the driver gave no message)"


class Runner:
    """Runs a validated script on the current tab.

    The caller starts a browser first when none is running. `env` gives
    what lies outside the runner:
    - env.save_screenshot(path, overwrite, data): writes the PNG (path None:
      a new file in the scratch folder) and returns its absolute path.
    """

    def __init__(self, script, deadline, timeout_seconds, env):
        self.script = script
        self.vars = Variables(script)
        self.env = env
        self.errors = []
        self.notices = []    # the output's notices, once per step and text
        # Iterations of loops under on_error continue, the only ones whose
        # failures are recorded: the M in "N of M iterations failed" (L7).
        self.iterations = 0
        # The deadlines in force, as (time, step path or None for the run,
        # timeout_seconds): the run's, then each container step's own.
        self.limits = [(deadline, None, timeout_seconds)]
        # switch_tab (D52): the tab the run started in, the tab it last
        # switched into, the highest tab number at the start or the last
        # switch ("newest" picks only above it), and tab ids by target, to
        # name a closed opener. came_from: for a tab switched into by
        # "newest" or by id, the tab the run was in before (spec §8.1;
        # "opener" returns there from a tab with no opener). The start
        # times of the current step and of the one before it ("newest"
        # counts only a popup that closed after the step before it began).
        start = state.acting()
        self.start_id = start.id if start is not None else None
        self.switched = None
        self.came_from = {}
        self.mark = state._next_tab - 1
        self.step_began = self.before_began = time.monotonic()
        self.known = {}
        self._remember()
        # The tab the run ended in, when not the one it started in.
        self.ended_in = None

    async def run(self):
        """Returns the output object (§4.5)."""
        # A tab that closes stops the running step's task, not the run's
        # (D50): the run then ends with its output, as for a lost browser.
        if state.current_call is not None:
            state.current_call.target = None
        error = None
        try:
            await self._steps(self.script["steps"], "steps")
        except StepFailed as e:
            error = e.error
        # The current tab, not the call's: after a close the call's tab is
        # the closed one (phase 5 review L1).
        end = state.current() if state.browser is not None else None
        if end is not None and end.id != self.start_id:
            # The agent's next call acts there (advice-4 B).
            self.ended_in = end.id
        out = self.vars.output()
        result = None
        if error is None:
            result = out.get(self.script["result"]) \
                if "result" in self.script else out
        return {"result": result, "vars": out, "errors": self.errors,
                "notices": self.notices, "error": error}

    def _notice(self, step, path, notice):
        """A step's limit notice (§2.1, §4.5): one entry per step and text,
        with the iterations it came in (null outside loops)."""
        iteration = self.vars.iteration()
        for entry in self.notices:
            if entry["step"] == path and entry["notice"] == notice:
                if iteration is not None:
                    entry["iterations"].append(iteration)
                return
        self.notices.append({"step": path, "name": step.get("name"),
                             "notice": notice,
                             "iterations": None if iteration is None
                             else [iteration]})

    # -- failures --

    async def _url(self):
        call = state.current_call
        if (state.tab is None or _lost_browser() is not None
                or (call is not None and call.tab_closed is not None)):
            return None
        try:
            return await asyncio.wait_for(
                state.tab.evaluate("location.href"), 2)
        except BaseException as e:
            if isinstance(e, asyncio.CancelledError):
                raise
            return None

    async def _failed(self, step, path, message, ends=None):
        call = state.current_call
        if "wheel" in step and call is not None and call.mouse_stage:
            message = call.delivery_detail(message)
            if call.mouse_pending:
                ends = "run"  # no loop may absorb a possibly delivered wheel
        here = state.acting() if state.browser is not None else None
        return StepFailed({"step": path, "name": step.get("name"),
                           "iteration": self.vars.iteration(),
                           "tab": here.id if here is not None else None,
                           "url": await self._url(), "message": message},
                          ends)

    async def _browser_failed(self, step, path, code):
        """D49: a lost browser ends the run, like its deadline."""
        how = f" (exit code {code})"
        return await self._failed(
            step, path, f"Chrome is no longer running{how}; the run stopped. "
            "Call browser_open to start a browser again.", ends="browser")

    async def _tab_failed(self, step, path):
        """D50: the tab the run acts on closed. The run ends, as for a lost
        browser (D49); nothing is done on another tab."""
        call = state.current_call
        closed, now = call.tab_closed
        if call.stopping is not None:
            # It was the last tab: wait for the browser to stop.
            try:
                await asyncio.wait_for(asyncio.shield(call.stopping), 15)
            except Exception:
                pass
        if now is None:
            text = (f"tab {closed} closed during the call; it was the last "
                    "tab, so the browser stopped. The run stopped. Call "
                    "browser_open to start a browser.")
        else:
            text = (f"tab {closed} closed during the call; the current tab "
                    f"is now {now}. The run stopped.")
        return await self._failed(step, path, text, ends="browser")

    def _sent(self, call):
        """The step whose action was sent before the run's tab closed, as
        (kind, step, path); None if no step's action was. A script that a
        container evaluates for its condition is no step's action."""
        if call.sent is None or call.sent[1] is None:
            return None
        kind, (step, path) = call.sent
        return kind, step, path

    def _not_run(self, path):
        """What did not run when the run stopped after the step at path:
        the rest of its top-level step, then the top-level steps after."""
        top = re.match(r"steps\[(\d+)\]", path)
        i = int(top.group(1))
        parts = [] if path == top.group(0) else [f"the rest of {top.group(0)}"]
        parts += [f"steps[{j}]"
                  for j in range(i + 1, len(self.script["steps"]))]
        return parts

    async def _sent_then_closed(self, call, sent):
        """D50 amended: the step's action was sent, then its tab closed, as
        a sign-in or payment popup closes on its button. The step succeeds
        and its notice goes into notices.
        - A click, key press, submit or WebMCP call goes on in the tab that
          opened the closed one, which is now current.
        - Another current tab may be unrelated, so the run stops there.
        - A wheel always stops the run on closure, even with an opener.
        - A script (an eval step, an if or until condition) may not have
          caused the close, nor finished: its value is null, and the run
          stops (final re-check N3)."""
        kind, step, path = sent
        closed, now = call.tab_closed
        text = state.sent_text(kind, closed, now)
        self._notice(step, path, state.sent_notice(kind, closed, now))
        if kind == "script" and "eval" in step and "as" in step:
            self.vars.set(step["as"], None)
        if now is None:
            if call.stopping is not None:
                try:
                    await asyncio.wait_for(asyncio.shield(call.stopping), 15)
                except Exception:
                    pass
            raise await self._failed(
                step, path, f"{text}. The run stopped. Call browser_open to "
                "start a browser.", ends="browser")
        if kind == "mouse wheel":
            raise await self._failed(step, path, f"{text}. The run stopped.", ends="browser")
        parts = self._not_run(path)
        if kind == "script" and ("if" in step or "repeat" in step):
            # The condition's container did not finish either.
            parts.insert(0, f"the rest of {path}")
        new = state.current()
        if kind == "script":
            why = "; a script may not have caused the close, so the run " \
                "stopped"
        elif (new is not None and call.ts.opener is not None
                and call.ts.opener == new.tab.target_id):
            call.ts = new
            call.tab_closed = None
            call.sent = None
            return None
        else:
            why = f", which did not open tab {closed}, so the run stopped"
        if not parts:
            return None     # nothing was left to run
        raise await self._failed(
            step, path, f"{text}{why}. Not run: {', '.join(parts)}.",
            ends="browser")

    def _limit_failure_kind(self, limit, path):
        """What a deadline ends: the run, a container, or only the step."""
        owner = limit[1]
        if owner is None:
            return "run"
        return None if owner == path and limit not in self.limits else owner

    def _deadline_message(self, limit, path, detail):
        _at, owner, seconds = limit
        if owner is None:
            return (f"the run exceeded its deadline (timeout_seconds="
                    f"{_n(seconds)}): {detail}. Raise browser_run's "
                    "timeout_seconds to wait longer.")
        if owner == path:
            return (f"the step exceeded its deadline (timeout_seconds="
                    f"{_n(seconds)}): {detail}. Raise the step's "
                    "timeout_seconds to wait longer.")
        return (f"the step exceeded the deadline of {owner} (timeout_seconds="
                f"{_n(seconds)}): {detail}. Raise timeout_seconds on {owner} "
                "to wait longer.")

    async def _check_start(self, step, path):
        """Before a step starts: Chrome still running, and every deadline in
        force (the run's, each enclosing container's) still ahead."""
        call = state.current_call
        if call is not None and call.tab_closed is not None:
            sent = self._sent(call)
            closed, now = call.tab_closed
            if (_loose(step) and now is not None
                    and (sent is None or sent[0] not in ("script", "mouse wheel"))):
                # The tab closed between steps, and this switch_tab says
                # where the run goes (D52): it does not fail on it.
                if sent is not None:
                    kind, s_step, s_path = sent
                    self._notice(s_step, s_path,
                                 state.sent_notice(kind, closed, now))
                call.ts = state.current()
                call.tab_closed = None
                call.sent = None
            elif sent is None:
                raise await self._tab_failed(step, path)
            else:
                # The tab closed after the step before had sent its action.
                await self._sent_then_closed(call, sent)
        code = _lost_browser()
        if code is not None:
            raise await self._browser_failed(step, path, code)
        limit = min(self.limits, key=lambda x: x[0])
        if time.monotonic() >= limit[0]:
            raise await self._failed(
                step, path, self._deadline_message(
                    limit, path, "the step could not start"),
                ends=self._limit_failure_kind(limit, path))

    # -- steps --

    async def _steps(self, steps, path):
        for i, step in enumerate(steps):
            await self._step(step, f"{path}[{i}]")

    async def _step(self, step, path):
        action = next(k for k in step if k in ACTIONS)
        self.before_began, self.step_began = self.step_began, time.monotonic()
        retries = step.get("retries", 0)
        delay = step.get("retry_delay_seconds", DEFAULT_RETRY_DELAY)
        attempt = 0
        while True:
            await self._check_start(step, path)
            errors_before = len(self.errors)
            iterations_before = self.iterations
            home = self.vars.home()
            saved = dict(home)
            try:
                value = await self._attempt(step, path, action)
                break
            except StepFailed as e:
                # The run's end, or a deadline of a container around this
                # step, is not this step's to retry.
                if e.ends is not None:
                    raise
                if attempt >= retries:
                    if retries:
                        # At the end of the first line, before any stack.
                        first, sep, rest = e.error["message"].partition("\n")
                        e.error["message"] = (
                            f"{first} (all {retries + 1} attempts of {path} "
                            f"failed; retries={retries}. Raise retries to try "
                            f"more times.){sep}{rest}")
                    raise
                # A retried container starts again: what its failed attempt
                # recorded is dropped.
                del self.errors[errors_before:]
                self.iterations = iterations_before
                home.clear()
                home.update(saved)
                attempt += 1
                remaining = min(x[0] for x in self.limits) - time.monotonic()
                await asyncio.sleep(max(0.0, min(delay, remaining)))
        if "as" in step and action != "for_each":
            self.vars.set(step["as"], value)

    async def _attempt(self, step, path, action):
        if action in ("for_each", "if", "repeat"):
            own = None
            if "timeout_seconds" in step:
                t = step["timeout_seconds"]
                own = (time.monotonic() + t, path, t)
                self.limits.append(own)
            try:
                return await getattr(self, "_" + action)(step, path)
            except StepFailed as e:
                # Its own deadline ended the container; outside it, that is
                # an ordinary failure (an outer continue or its own retries
                # may act on it).
                if own is not None and e.ends == path:
                    e.ends = None
                raise
            finally:
                if own is not None:
                    self.limits.remove(own)
        return await self._bounded(
            step, path,
            lambda deadline: self._act(step, path, action, deadline))

    async def _bounded(self, step, path, act):
        """Run one action under the earliest deadline in force: the step's
        own (timeout_seconds, default 30), a container's, or the run's."""
        t = step.get("timeout_seconds", DEFAULT_STEP_TIMEOUT)
        limit = min([(time.monotonic() + t, path, t)] + self.limits,
                    key=lambda x: x[0])
        deadline = limit[0]
        state.waiting(None)
        call = state.current_call
        if call is not None:
            call.step = (step, path)
            call.mouse_stage = None
            call.mouse_pending = False
            call.sent = None
            call.loose = _loose(step)
        # The step runs as its own task, which a closing tab stops (D50).
        task = asyncio.ensure_future(act(deadline))
        if call is not None:
            call.target = task
        try:
            # Exactly the deadline (review L1): the actions that wait check
            # it themselves, and a call that does not return is cut off.
            return await asyncio.wait_for(
                task, max(0.0, deadline - time.monotonic()))
        except asyncio.CancelledError:
            if (call is None or call.tab_closed is None
                    or asyncio.current_task().cancelling()):
                raise
            sent = self._sent(call)
            if sent is not None:
                return await self._sent_then_closed(call, sent)
            raise await self._tab_failed(step, path) from None
        except StepFailed:
            raise
        except (state.DeadlineExpired, asyncio.TimeoutError,
                _BrowserLost, Exception) as e:
            if call is not None and await call.tab_closed_after(e):
                sent = self._sent(call)
                if sent is not None:
                    return await self._sent_then_closed(call, sent)
                raise await self._tab_failed(step, path) from None
            code = await _lost_browser_after(e)
            if code is not None:
                raise await self._browser_failed(step, path, code) from None
            if not isinstance(e, (state.DeadlineExpired,
                                  asyncio.TimeoutError)):
                raise await self._failed(step, path, _message(e)) from None
            detail = getattr(e, "detail", None) or (
                state.current_call.waiting if state.current_call else None) \
                or "the step did not finish"
            raise await self._failed(
                step, path, self._deadline_message(limit, path, detail),
                ends=self._limit_failure_kind(limit, path)) from None
        finally:
            if call is not None:
                call.target = None
                call.step = None
                call.loose = False

    # -- switch_tab (D52, spec §8.1) --

    def _remember(self):
        for ts in state.tabs.values():
            self.known[ts.tab.target_id] = ts.id

    @staticmethod
    def _open_tabs():
        """The open tabs by id and URL, not title (advice-4 F)."""
        rows = [f"{ts.id} {ts.url or 'about:blank'}"
                + (" (current)" if ts.id == state.current_id else "")
                for ts in state.tabs.values()]
        return f"The open tabs: {', '.join(rows)}."

    async def _newest(self, step, deadline):
        """The newest open tab the run's tab opened since the mark; waits
        for one within the step's deadline."""
        here = state.acting()
        own = step.get("timeout_seconds", DEFAULT_STEP_TIMEOUT)
        began = time.monotonic()
        state.waiting(f"no tab opened from {here.id}")
        while True:
            found = [t for t in state.tabs.values()
                     if t.opener is not None
                     and t.opener == here.tab.target_id
                     and int(t.id[1:]) > self.mark]
            if found:
                return max(found, key=lambda t: int(t.id[1:]))
            gone = [i for i, (opener, when) in state.closed.items()
                    if opener is not None and opener == here.tab.target_id
                    and int(i[1:]) > self.mark
                    and when >= self.before_began]
            if gone:
                # A popup that came and went during the step before: waiting
                # longer cannot help (phase 5 review L2). One that closed
                # earlier is passed over, as the popup asked for may still
                # be coming (plan 5.11 R1).
                last = max(gone, key=lambda i: int(i[1:]))
                raise actions.ActionError(
                    f'switch_tab "newest": tab {last}, opened from {here.id}, '
                    f"closed before the run could switch to it. "
                    f"{self._open_tabs()}")
            now = time.monotonic()
            if now >= deadline - 0.05:
                if deadline >= began + own - 0.5:
                    raise actions.ActionError(
                        f"No tab opened from {here.id} within {_n(own)} s "
                        "(timeout_seconds). Raise the step's "
                        f"timeout_seconds. {self._open_tabs()}")
                raise state.DeadlineExpired(
                    f"no tab opened from {here.id}. {self._open_tabs()}")
            if _lost_browser() is not None:
                raise _BrowserLost()
            await asyncio.sleep(min(0.05, max(0.0, deadline - 0.05 - now)))

    def _opener(self):
        """The tab the run came from: the opener of the tab it last
        switched into; for a tab no tab opened, the tab the run was in
        before it switched into it; with no switch, the tab it started
        in."""
        base = self.switched
        if base is None:
            ts = state.tabs.get(self.start_id)
            if ts is None:
                raise actions.ActionError(
                    f'switch_tab "opener": tab {self.start_id}, where the '
                    f"run started, is closed. {self._open_tabs()}")
            return ts
        if base.opener is None:
            # No tab opened it: back to the tab the run was in before it
            # switched into it (spec §8.1, plan 5.11 R2). With none, the run
            # is already where it came from, which counts as success (D52;
            # phase 5 review L3).
            back = self.came_from.get(base.id, base)
            if state.tabs.get(back.id) is not back:
                where = ("where the run is" if back is base
                         else f"which the run left for {base.id}")
                raise actions.ActionError(
                    f'switch_tab "opener": tab {back.id}, {where}, is '
                    f"closed. {self._open_tabs()}")
            return back
        ts = next((t for t in state.tabs.values()
                   if t.tab.target_id == base.opener), None)
        if ts is None:
            name = self.known.get(base.opener)
            who = (f"tab {name}, which opened {base.id}," if name
                   else f"the tab that opened {base.id}")
            raise actions.ActionError(
                f'switch_tab "opener": {who} is closed. {self._open_tabs()}')
        return ts

    async def _switch_tab(self, step, deadline):
        raw = step["switch_tab"]
        target = self.vars.substitute(raw)
        if target != raw and not TAB_TARGET.match(target):
            raise actions.ActionError(
                f"switch_tab {raw} is {target!r}, not \"newest\", "
                '"opener" or a tab id such as "t3"')
        call = state.current_call
        if target == "newest" and call is not None:
            # It waits on the run's tab, so a close of that tab fails it
            # (D50).
            call.loose = False
        while True:
            if target == "newest":
                ts = await self._newest(step, deadline)
            elif target == "opener":
                ts = self._opener()
            else:
                ts = state.tabs.get(target)
                if ts is None:
                    raise actions.ActionError(
                        f"switch_tab: no open tab has the id {target!r}. "
                        f"{self._open_tabs()}")
            # A tab the page just opened may still be being set up (plan
            # 5.9).
            await zb.adoptions()
            if state.tabs.get(ts.id) is ts:
                break
            # It closed during that wait (phase 5 review M1): "newest" looks
            # again, and fails at once naming it if no other tab came.
            if target != "newest":
                raise actions.ActionError(
                    f"switch_tab: tab {ts.id} closed before the run could "
                    f"switch to it. {self._open_tabs()}")
        state.waiting(None)
        before = state.acting()
        state.make_current(ts)
        self._remember()
        if target != "opener" and before is not None and before is not ts:
            self.came_from[ts.id] = before
        self.switched = ts
        self.mark = state._next_tab - 1
        await zb.activate(ts)
        return ts.id

    async def _act(self, step, path, action, deadline):
        sub = self.vars.substitute
        nav = step.get("navigation_start_seconds", 0.3)
        if action == "sleep":
            seconds = step["sleep"]
            state.waiting(f"the sleep of {_n(seconds)} s did not finish")
            end = time.monotonic() + seconds
            # In short slices, so a Chrome that stops ends the run at once
            # (D49) instead of after the whole sleep.
            while True:
                now = time.monotonic()
                if now >= end:
                    return True
                if now >= deadline:
                    raise state.DeadlineExpired(
                        f"the sleep of {_n(seconds)} s did not finish")
                if _lost_browser() is not None:
                    raise _BrowserLost()
                await asyncio.sleep(min(0.1, end - now, deadline - now))
        if action == "switch_tab":
            if state.browser is None:
                raise actions.ActionError(
                    "no browser is running; a goto step starts one")
            return await self._switch_tab(step, deadline)
        if action == "goto":
            raw = step["goto"]
            url = sub(raw)
            if state.browser is None:
                raise actions.ActionError("no browser is running")
            if url != raw:
                # A URL from page data, such as an href read off the page:
                # a relative one is resolved against the current page
                # (review L5), and the result must be http or https (§4.4).
                given = url
                url = urllib.parse.urljoin(
                    await state.tab.evaluate("location.href"), url)
                if urllib.parse.urlsplit(url).scheme.lower() not in (
                        "http", "https"):
                    raise actions.ActionError(
                        f"goto {given!r} is not an http:// or https:// URL; "
                        "it was not opened")
            final, _title = await actions.navigate(deadline, url)
            return final
        if state.browser is None:
            raise actions.ActionError(
                "no browser is running; a goto step starts one")
        if action == "wait_for":
            return await actions.wait_for(deadline, sub(step["wait_for"]))
        if action == "eval":
            value, notice = await self._evaluate(step["eval"])
            # A step that stores a value but whose script ends with no
            # value: say so, as browser_eval does (review L3).
            if notice is not None and "as" in step:
                self._notice(step, path, notice)
            return value
        if action == "read":
            selector = step["read"]
            text, _url = await actions.read(
                deadline, None if selector is None else sub(selector))
            return text
        if action == "wheel":
            fields = {key: sub(value) if key == "selector"
                      else self.vars.substitute_arguments(value)
                      for key, value in step["wheel"].items()}
            mouse.validate("wheel", fields)
            return await actions.mouse_action(deadline, "wheel", fields)
        if action == "click":
            url, _title = await actions.click(deadline, sub(step["click"]),
                                              nav)
            return url
        if action == "type":
            length, _page = await actions.type_text(
                deadline, sub(step["type"]), sub(step["value"]),
                step.get("submit", False), nav)
            return length
        if action == "press":
            key = zkeys.resolve_key(sub(step["press"]))
            mask = zkeys.modifier_mask(step.get("modifiers"))
            commands = zkeys.check_commands(step.get("commands"))
            selector = step.get("selector")
            url, _title = await actions.press(
                deadline, key, mask, commands,
                None if selector is None else sub(selector), nav)
            return url
        if action == "settle":
            options = zsettle.check_settle(step["settle"])
            if options.get("selector") is not None:
                options = dict(options, selector=sub(options["selector"]))
            notices = await actions.settle(
                deadline, options,
                step.get("timeout_seconds", DEFAULT_STEP_TIMEOUT),
                skipped="the settle step stopped")
            for notice in notices:
                self._notice(step, path, notice)
            return True
        if action == "webmcp_call":
            arguments = self.vars.substitute_arguments(
                step.get("arguments", {}))
            _url, output = await actions.webmcp_call(
                deadline, step["webmcp_call"], arguments,
                step.get("frame_id"), nav)
            return output
        if action == "webmcp_list":
            _url, tools = await actions.webmcp_list(deadline)
            return tools
        if action == "screenshot":
            selector = step.get("selector")
            data = await actions.screenshot(
                deadline, step.get("full_page", False),
                None if selector is None else sub(selector))
            target = step["screenshot"]
            return str(self.env.save_screenshot(
                None if target is None else sub(target),
                step.get("overwrite", False), data))
        raise AssertionError(action)

    async def _evaluate(self, script):
        bindings = {}
        if _NAMES_VARS.search(script):
            bindings["vars"] = self.vars.vars_object()
        if _NAMES_LISTS.search(script):
            bindings["lists"] = self.vars.lists_object()
        json_text, notice = await actions.evaluate(script, bindings)
        return json.loads(json_text), notice

    @staticmethod
    async def _value(evaluation):
        value, _notice = await evaluation
        return value

    async def _condition(self, step, path, key):
        """The JSON value of an if or until script; its failure is the
        step's, its message prefixed with the key."""
        try:
            return await self._bounded(
                step, path,
                lambda _d: self._value(self._evaluate(step[key])))
        except StepFailed as e:
            if e.ends is None or e.ends == path:
                e.error["message"] = f"{key}: {e.error['message']}"
            raise

    def _substitute_all(self, value):
        if isinstance(value, str):
            return self.vars.substitute(value)
        if isinstance(value, dict):
            return {k: self._substitute_all(x) for k, x in value.items()}
        if isinstance(value, list):
            return [self._substitute_all(x) for x in value]
        return value

    # -- containers --

    async def _if(self, step, path):
        value = await self._condition(step, path, "if")
        branch = "then" if _truthy(value) else "else"
        if branch in step:
            await self._steps(step[branch], f"{path}.{branch}")
        return value

    async def _for_each(self, step, path):
        source = step["for_each"]
        if isinstance(source, list):
            try:
                items = self._substitute_all(source)
            except VariableError as e:
                raise await self._failed(step, path, str(e)) from None
        else:
            try:
                items = self.vars.read(source)
            except VariableError as e:
                raise await self._failed(step, path, str(e)) from None
            if not isinstance(items, list):
                raise await self._failed(
                    step, path, f'for_each "{source}" is {_kind(items)}, '
                    "not a list")
        on_error = step.get("on_error", "stop")
        frame = self.vars.enter_loop(path)
        try:
            for i, item in enumerate(items):
                self.vars.begin_iteration(frame, i, item)
                if on_error == "continue":
                    self.iterations += 1
                try:
                    await self._steps(step["steps"], f"{path}.steps")
                except StepFailed as e:
                    if e.ends is not None or on_error == "stop":
                        self.vars.end_iteration(frame)
                        raise
                    self.errors.append(e.error)
                    self.vars.end_iteration(frame, discard=True)
                    continue
                self.vars.end_iteration(frame)
        finally:
            self.vars.exit_loop(frame)
        return None

    async def _repeat(self, step, path):
        """Runs the steps, then until, which sees the iteration's values. A
        failing until fails the repeat itself, whatever on_error says."""
        limit = step.get("max_iterations", DEFAULT_MAX_ITERATIONS)
        on_error = step.get("on_error", "stop")
        frame = self.vars.enter_loop(path)
        try:
            for i in range(limit):
                self.vars.begin_iteration(frame, i)
                if on_error == "continue":
                    self.iterations += 1
                discard = False
                try:
                    await self._steps(step["repeat"], f"{path}.repeat")
                except StepFailed as e:
                    if e.ends is not None or on_error == "stop":
                        self.vars.end_iteration(frame)
                        raise
                    self.errors.append(e.error)
                    discard = True
                frame.finishing = discard
                try:
                    done = _truthy(await self._condition(step, path, "until"))
                finally:
                    frame.finishing = None
                    self.vars.end_iteration(frame, discard=discard)
                if done:
                    return i + 1
        finally:
            self.vars.exit_loop(frame)
        raise await self._failed(
            step, path, f"repeat stopped at max_iterations ({limit}): until "
            "was still not true. Raise max_iterations to allow more.")
