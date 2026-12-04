"""browser_eval's evaluation (spec §7, D35, U1, U2): one script parameter
that is an expression or statements whose last expression is the result.

Mechanism, proved by the step 1.1 probes:
- Form, chosen at compile time only. Each form is compiled inside an
  uncalled async arrow, so top-level await compiles. Deviation from spec §7,
  same behaviour: the compile check is a non-REPL Runtime.evaluate of
  `void <arrow>` with throwOnSideEffect, not Runtime.compileScript, which
  fails with "Runtime agent is not enabled" while console capture is off
  (the Runtime domain is enabled only for capture, D25). Creating the
  uncalled arrow runs nothing; a script whose brackets close the arrow early
  would put code outside it, and throwOnSideEffect refuses that code before
  it runs (step 1.9 probe, probe_compile.py). A script that starts with `{` is checked as an expression
  first, `(async () => (\\n…\\n))`, and if that compiles it is evaluated in
  parentheses, as the DevTools console does. Every other script is checked
  as statements, `(async () => {\\n…\\n})`. A runtime error is never retried
  in another form, so the script runs at most once.
- Evaluate: Runtime.evaluate in REPL mode, statements wrapped as `{\\n…\\n}`
  for a fresh block scope each call. It keeps the options tab.evaluate set:
  userGesture and allowUnsafeEvalBlockedByCSP.
- Serialise: REPL mode does not await a promise that is the last value, so
  the kept object goes through Runtime.callFunctionOn running SERIALISE with
  awaitPromise, which awaits a promise or thenable and runs nothing of the
  script again. It is strict, so a symbol stays a symbol. A primitive has no
  object id and is converted by its type.
- Release: the kept object is released after serialising.

The agent's script starts on each wrapper's first line (D45), so a 0-based
CDP line number + 1 is the agent's line; on that first line the column is
corrected by the wrapper's prefix. No script name is added, so page stack
traces show <anonymous>, as for the DevTools console.

zendriver is not imported here: the cdp module is passed in, and the module
imports nothing from ayder_cli.
"""
import json

NO_VALUE = ("[The script's last statement has no value; end it with an "
            "expression to return one.]")

# Awaits the kept value, then returns [kind, text]: "json" with the
# JSON.stringify text, "text" with a descriptive JSON string for a top-level
# value JSON cannot hold (U1), or "none" for undefined. Nested values are
# left to JSON.stringify. A node is told by nodeType and nodeName with a
# non-plain tag, not by instanceof, so a node from another frame counts.
SERIALISE = r"""async function () {
  'use strict';
  const v = await this;
  const tag = (x) => {
    try { return Object.prototype.toString.call(x).slice(8, -1); }
    catch (e) { return 'Object'; } };
  const isNode = (x) => x !== null && typeof x === 'object'
    && typeof x.nodeType === 'number' && typeof x.nodeName === 'string'
    && tag(x) !== 'Object';
  const className = (x) => {
    try { const c = x.constructor; if (c && c.name) return c.name; }
    catch (e) {}
    return tag(x); };
  const signature = (f) => {
    let src;
    try { src = Function.prototype.toString.call(f); }
    catch (e) { return 'function'; }
    let depth = 0, quote = null, end = src.length;
    for (let i = 0; i < src.length; i++) {
      const c = src[i];
      if (quote) { if (c === '\\') i++; else if (c === quote) quote = null; continue; }
      if (c === '"' || c === "'" || c === '`') quote = c;
      else if (c === '(' || c === '[') depth++;
      else if (c === ')' || c === ']') depth--;
      else if (depth === 0 && c === '=' && src[i + 1] === '>') { end = i + 2; break; }
      else if (depth === 0 && c === '{') { end = i; break; }
    }
    return src.slice(0, end).replace(/\s+/g, ' ').trim();
  };
  const describe = (x) => {
    if (typeof x === 'function') return signature(x);
    if (typeof x === 'symbol') return x.toString();
    if (typeof x === 'bigint') return String(x) + 'n';
    if (isNode(x)) {
      let d = x.nodeName.toLowerCase();
      if (x.nodeType === 1) {
        if (x.id) d += '#' + x.id;
        if (typeof x.className === 'string' && x.className.trim())
          d += '.' + x.className.trim().split(/\s+/).join('.');
      }
      return className(x) + ' ' + d;
    }
    return className(x);
  };
  const described = (x) => ['text', JSON.stringify(describe(x))];
  if (v === undefined) return ['none', null];
  if (typeof v === 'function' || typeof v === 'symbol' || isNode(v))
    return described(v);
  let s;
  try { s = JSON.stringify(v); } catch (e) { return described(v); }
  if (s === undefined) return described(v);
  return ['json', s];
}"""


class EvalFailed(Exception):
    """The script failed: a syntax error or a runtime error. The message
    follows `eval failed: `."""


def _description(exc):
    obj = getattr(exc, "exception", None)
    if obj is not None and getattr(obj, "description", None):
        return obj.description
    return exc.text or "unknown error"


def _syntax_error(exc, form, prefix):
    """`SyntaxError (read as <form>, line L, column C): <message>`, with the
    line and column in the agent's script. The script starts on the
    wrapper's first line, after `prefix`."""
    msg = _description(exc).split("\n")[0]
    if msg.startswith("SyntaxError: "):
        msg = msg[len("SyntaxError: "):]
    column = exc.column_number + 1
    if exc.line_number == 0:
        column -= len(prefix)
    return EvalFailed(
        f"SyntaxError (read as {form}, line {exc.line_number + 1}, "
        f"column {column}): {msg}")


def _is_parse_error(exc):
    """A parse error is a SyntaxError with no stack trace that carries its
    position in the wrapped source. That position is never line 0, column
    0: the wrapper's opening bracket is there. A SyntaxError raised while
    the script runs is not one: with capture on it has a stack trace, and
    without one (Chrome attaches stack traces only while the Runtime domain
    is enabled, and a rejection made in native code never has one) REPL
    mode reports it at line 0, column 0 (advice 2, F1)."""
    obj = getattr(exc, "exception", None)
    return (obj is not None and obj.class_name == "SyntaxError"
            and exc.stack_trace is None
            and (exc.line_number, exc.column_number) != (0, 0))


_CHECK = "void "


async def _compiles(tab, cdp, source):
    """None when `source` (an uncalled arrow) compiles; else the exception
    details: a SyntaxError with its position, or an EvalError when code
    would run outside the arrow."""
    _ro, exc = await tab.send(cdp.runtime.evaluate(
        expression=_CHECK + source, throw_on_side_effect=True,
        allow_unsafe_eval_blocked_by_csp=True))
    return exc


def _primitive(ro):
    """(json_text, notice) for a result with no object id."""
    if ro.type_ == "undefined":
        return "null", NO_VALUE
    unser = ro.unserializable_value
    if unser is not None:
        if ro.type_ == "bigint":
            return json.dumps(str(unser)), None   # JSON.stringify throws on it
        return ("0" if unser == "-0" else "null"), None   # NaN, ±Infinity
    return json.dumps(ro.value, ensure_ascii=False), None


async def evaluate(tab, cdp, script):
    """Evaluate the agent's script once. Returns (json_text, notice), where
    notice is None or NO_VALUE. Raises EvalFailed."""
    # The script starts on each wrapper's first line, so its line numbers
    # are the agent's; no script name is added (D45: a name in page stack
    # traces is an automation marker).
    expr_arrow = "(async () => ("
    if script.lstrip().startswith("{") and await _compiles(
            tab, cdp, expr_arrow + script + "\n))") is None:
        form, prefix = "an expression", "("
        source = prefix + script + "\n)"
    else:
        arrow = "(async () => {"
        exc = await _compiles(tab, cdp, arrow + script + "\n})")
        if exc is not None:
            if _is_parse_error(exc):
                raise _syntax_error(exc, "statements", _CHECK + arrow)
            raise EvalFailed(
                "SyntaxError (read as statements): a closing bracket ends the "
                "script early; nothing ran")
        form, prefix = "statements", "{"
        source = prefix + script + "\n}"
    ro, exc = await tab.send(cdp.runtime.evaluate(
        expression=source, repl_mode=True, await_promise=True,
        user_gesture=True, allow_unsafe_eval_blocked_by_csp=True))
    if exc is not None:
        if ro is not None and ro.object_id is not None:
            await _release(tab, cdp, ro.object_id)
        if _is_parse_error(exc):
            raise _syntax_error(exc, form, prefix)   # e.g. a top-level return
        raise EvalFailed(_description(exc))
    if ro.object_id is None:
        return _primitive(ro)
    try:
        res, exc = await tab.send(cdp.runtime.call_function_on(
            SERIALISE, object_id=ro.object_id, await_promise=True,
            return_by_value=True))
    finally:
        await _release(tab, cdp, ro.object_id)
    if exc is not None:
        raise EvalFailed(_description(exc))   # a rejected promise
    kind, text = res.value
    if kind == "none":
        return "null", NO_VALUE
    return text, None


async def _release(tab, cdp, object_id):
    try:
        await tab.send(cdp.runtime.release_object(object_id))
    except Exception:
        pass   # the page may have navigated; the object is gone with it
