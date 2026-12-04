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
               "selector", "screenshot")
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
        # (where, what, name, enclosing loops' item names) read through ${…}
        # or as a for_each source.
        self.references = []
        self.item_stack = []   # the item names of the loops around a step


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
                     tuple(self.item_stack)))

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
            return
        if isinstance(value, dict) and isinstance(value.get("selector"), str):
            self.placeholders(value["selector"], where, "settle.selector")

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
                                        tuple(self.item_stack)))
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
        for where, what, name, enclosing in self.references:
            if name in enclosing or name in stored_names:
                continue
            if name in item_names:
                self.problem(where, f"{what}: {name} is the item of a loop "
                             "that does not contain this step")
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
        if result is not None and result not in stored_names:
            if result in item_names:
                self.problem("result", f'result "{result}" names a loop\'s '
                             "item, which is set only inside its loop")
            else:
                self.problem("result", f'result "{result}" names no step\'s '
                             "as")


KEYS = (set(COMMON) | {"navigation_start_seconds"}
        | {x for e in EXTRA.values() for x in e})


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
                items[here] = step["as"]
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
        frame.current = {}

    def exit_loop(self, frame):
        assert self.frames[-1] is frame
        self.frames.pop()
        home = self.frames[-1].current if self.frames else self.top
        for name in frame.collected:
            home[name] = frame.lists[name]

    def iteration(self):
        """The running loops' indexes, outermost first; None outside."""
        return [f.index for f in self.frames] or None

    # -- values --

    def set(self, name, value):
        (self.frames[-1].current if self.frames else self.top)[name] = value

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
            raise VariableError(f"{name} is a loop's item; it is set only "
                                "inside its loop")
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
        their finished iterations."""
        merged = {}
        for frame in self.frames:
            merged.update({k: list(v) for k, v in frame.lists.items()})
        return merged

    def output(self):
        """The output's vars: every stored name, null when never set. Loop
        items are not included."""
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

