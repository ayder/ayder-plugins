"""F4, settle (spec §6, M10, AC-8): scroll through the page, or through one
scrollable element, and wait until it stops loading, before a read or an
evaluation.

The routine runs in the page as one Runtime.evaluate of an arrow function
called with the options, so it defines nothing on the page. It measures
loading with a PerformanceObserver for resource entries, which sees every
new request even when the page has filled its resource-timing buffer
(performance.getEntriesByType stops at the buffer's size). No Network domain
is enabled. The routine keeps to its own time budget, the call's remaining
deadline minus RESERVE_SECONDS for the read that follows, and always
scrolls back to where it started.

zendriver is not imported here: the cdp module is passed in, and the module
imports nothing from ayder_cli.
"""
import asyncio
import json
import math
import time

import zendriver_tools_state as state
import zendriver_tools_validation as v

# Kept from the call's deadline for the read or evaluation after settling.
RESERVE_SECONDS = 3

DEFAULTS = {"max_scrolls": 30, "idle_ms": 300,
            "max_wait_per_scroll_seconds": 1, "image_wait_seconds": 2,
            "selector": None}

_RULE = "settle must be true, false or an object with any of: " + \
    ", ".join(DEFAULTS)


def time_notice(timeout_seconds):
    return (f"[Settle stopped at its time limit (timeout_seconds="
            f"{timeout_seconds}); content further down may not have loaded. "
            f"Raise timeout_seconds.]")


def _s(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


def scrolls_notice(max_scrolls):
    return (f"[Settle stopped after {_s(max_scrolls, 'scroll')} (max_scrolls) "
            f"before reaching the bottom of the page. Raise "
            f"settle.max_scrolls.]")


def unscrollable_notice(selector):
    what = ("the window does not scroll" if selector is None
            else f"{selector!r} does not scroll")
    return (f"[Settle: nothing could be scrolled ({what}). If the content "
            f"sits in a scrollable panel, set settle.selector to it.]")


def busy_notice(seconds, scrolls):
    return (f"[Settle: the page was still loading after {seconds:g} s "
            f"(max_wait_per_scroll_seconds) at {_s(scrolls, 'scroll')}. Raise "
            f"settle.max_wait_per_scroll_seconds.]")


def images_notice(count, seconds):
    return (f"[Settle: {_s(count, 'image')} had not loaded after {seconds:g} s "
            f"(image_wait_seconds). Raise settle.image_wait_seconds.]")


class Navigated(Exception):
    """The page navigated while settling; the read or the script did not
    run (phase 2 review M3)."""


def _number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value) or value < 0:
        raise v.ValidationError(
            f"settle.{name} must be a number of 0 or more (default "
            f"{DEFAULTS[name]}, no upper limit)")
    return value


def _got(value):
    """What a refusal says it got, as in `got the string "yes"`."""
    if isinstance(value, str):
        shown = value if len(value) <= 60 else value[:57] + "..."
        return f"got the string {json.dumps(shown)}"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"got the number {value!r}"
    if isinstance(value, list):
        return "got a list"
    return f"got {type(value).__name__}"


def _from_string(value):
    """A model's settle may reach the tool as a string (phase 5, 5.5):
    ayder turns "true" into True only for a parameter typed boolean, and
    settle is boolean or object. "true" and "false" (any case, spaces
    around ignored) and a JSON object string are read as what they say."""
    text = value.strip()
    if text.lower() == "true":
        return True
    if text.lower() == "false":
        return False
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            return parsed
    raise v.ValidationError(f"{_RULE}; {_got(value)}")


def check_settle(value):
    """None for no settling (false, or not given); otherwise the full
    options, defaults filled in. Raises v.ValidationError."""
    if isinstance(value, str):
        value = _from_string(value)
    if value is None or value is False:
        return None
    if value is True:
        return dict(DEFAULTS)
    if not isinstance(value, dict):
        raise v.ValidationError(f"{_RULE}; {_got(value)}")
    options = dict(DEFAULTS)
    for name, given in value.items():
        if name not in DEFAULTS:
            raise v.ValidationError(f"unknown settle option {name!r}; {_RULE}")
        if name == "max_scrolls":
            if isinstance(given, bool) or not isinstance(given, int) \
                    or given < 0:
                raise v.ValidationError(
                    "settle.max_scrolls must be an integer of 0 or more "
                    "(default 30, no upper limit)")
        elif name == "selector":
            if not isinstance(given, str) or not given.strip():
                raise v.ValidationError(
                    "settle.selector must be a non-empty CSS selector")
        else:
            _number(given, name)
        options[name] = given
    return options


# Runs in the page. Returns {invalid: true} for a selector that is not
# valid CSS, {missing: true} when it matches nothing, else {stopped:
# "bottom" | "max_scrolls" | "time", scrolls, busy: the scrolls whose wait
# reached its cap while resources kept finishing, pending: the rendered
# images still loading when image_ms ran out, unscrollable: "window" or
# "element" when nothing could be scrolled}.
_ROUTINE = r"""async (o) => {
  const now = () => performance.now();
  const end = now() + o.budget_ms;
  const left = () => end - now();
  const sleep = (ms) => new Promise((r) => setTimeout(r, Math.max(0, ms)));
  const frame = () => new Promise((r) => requestAnimationFrame(() => r()));
  let el = null;
  if (o.selector !== null) {
    try { el = document.querySelector(o.selector); }
    catch (e) { return {invalid: true}; }
    if (!el) return {missing: true};
  }
  const root = document.scrollingElement || document.documentElement;
  const top = () => el ? el.scrollTop : window.scrollY;
  // "instant": a page with CSS smooth scrolling is not animated (review M1).
  const setTop = (y) => (el || window).scrollTo({top: y, behavior: "instant"});
  const height = () => el ? el.scrollHeight : Math.max(
    root.scrollHeight, document.body ? document.body.scrollHeight : 0);
  const view = () => el ? el.clientHeight : window.innerHeight;
  const atBottom = () => top() + view() >= height() - 2;
  // Whether the target can scroll at all, by size: its content is taller
  // than its view (review R1).
  const fits = () => height() <= view() + 2;
  // A large element (a third of the window's height or more) whose content
  // overflows and may scroll: an app layout's panel (review R3).
  const panel = () => [...document.querySelectorAll("*")].some((e) =>
    e.scrollHeight > e.clientHeight + 2
    && e.clientHeight >= window.innerHeight / 3
    && ["auto", "scroll", "overlay"].includes(getComputedStyle(e).overflowY));
  let count = 0, observer = null;
  try {
    observer = new PerformanceObserver((l) => { count += l.getEntries().length; });
    observer.observe({type: "resource"});
  } catch (e) { observer = null; }
  // An idle_ms above per_scroll_ms raises the cap to it (review M2).
  const cap = Math.max(o.per_scroll_ms, o.idle_ms);
  // After a scroll that moved: let scroll handlers and IntersectionObservers
  // run. Then wait until no new resource has finished for idle_ms, or cap
  // at most. Returns true when the wait reached the cap (not the budget)
  // while new resources kept finishing.
  const quiet = async (moved) => {
    if (moved) await Promise.race([frame().then(frame), sleep(100)]);
    const capped = cap <= left();
    const stop = now() + Math.min(cap, Math.max(0, left()));
    const first = count;
    let seen = count, since = now();
    while (now() < stop) {
      await sleep(Math.min(25, stop - now()));
      if (count !== seen) { seen = count; since = now(); }
      else if (now() - since >= o.idle_ms) return false;
    }
    return capped && count !== first;
  };
  const start = top();
  let scrolls = 0, flat = 0, last = height(), stopped = "bottom";
  let busy = 0, pending = 0, grew = false;
  let unscrollable = null;
  try {
    // Let the page's observers see the starting view before it scrolls
    // away: lazy content already in view loads too.
    await Promise.race([frame().then(frame), sleep(100)]);
    for (;;) {
      if (left() <= 0) { stopped = "time"; break; }
      if (flat >= 2) break;
      if (scrolls >= o.max_scrolls) {
        // At the bottom of a page that did not grow: no notice (review L2).
        if (!(atBottom() && !grew)) stopped = "max_scrolls";
        break;
      }
      const before = top();
      setTop(before + Math.max(1, view()));
      scrolls++;
      if (await quiet(top() !== before)) busy++;
      const h = height();
      grew = h > last;
      if (grew) { last = h; flat = 0; }
      else if (atBottom()) flat++;
    }
    if (fits()) unscrollable = el ? "element" : (panel() ? "window" : null);
    if (stopped !== "time") {
      const stop = now() + Math.min(o.image_ms, Math.max(0, left()));
      // Images with no rendered box (inside display:none) never start
      // loading; they are not waited for (review L5).
      const loading = () => [...document.images].filter(
        (i) => !i.complete && i.getClientRects().length > 0);
      while (loading().length) {
        if (now() >= stop) {
          if (left() <= 0) stopped = "time";
          else pending = loading().length;
          break;
        }
        await sleep(Math.min(50, stop - now()));
      }
    }
  } finally {
    setTop(start);
    if (observer) observer.disconnect();
  }
  return {stopped, scrolls, busy, pending, unscrollable};
}"""


async def _evaluate(tab, cdp, expression):
    from zendriver.core.connection import ProtocolException
    try:
        ro, exc = await tab.send(cdp.runtime.evaluate(
            expression=expression, await_promise=True, return_by_value=True,
            allow_unsafe_eval_blocked_by_csp=True))
    except ProtocolException as e:
        # The message alone: str(e) can hold the command and its params,
        # the routine's whole source (review M3).
        raise _Failed((e.message or "error").strip().split("\n")[0])
    if exc is not None:
        obj = getattr(exc, "exception", None)
        detail = getattr(obj, "description", None) or exc.text
        raise _Failed(detail.split("\n")[0])
    return ro.value


class _Failed(Exception):
    pass


async def _current_url(tab, deadline):
    """The tab's URL once the new page can answer, within the deadline."""
    while True:
        try:
            return await tab.evaluate("location.href")
        except Exception:
            if time.monotonic() >= deadline:
                return "an unknown address"
            await asyncio.sleep(0.1)


async def settle(tab, cdp, options, deadline, timeout_seconds,
                 skipped="the script did not run"):
    """Settle the page with `options` (from check_settle) within the call's
    `deadline` (time.monotonic()), keeping RESERVE_SECONDS for the read.
    Returns the notices to show, a list of strings. A selector that matches
    nothing is waited for, like every lookup, until the deadline. Raises
    Navigated, naming the new URL and `skipped`, when the page navigates
    while settling, and v.ValidationError for a selector that is not CSS."""
    selector = options["selector"]
    if selector is not None:
        state.waiting(f"settle selector {selector!r} not found")
    start_url = await tab.evaluate("location.href")
    while True:
        budget = deadline - time.monotonic() - RESERVE_SECONDS
        if budget <= 0 and selector is None:
            return [time_notice(timeout_seconds)]
        args = {"budget_ms": max(0.0, budget) * 1000,
                "max_scrolls": options["max_scrolls"],
                "idle_ms": options["idle_ms"],
                "per_scroll_ms": options["max_wait_per_scroll_seconds"] * 1000,
                "image_ms": options["image_wait_seconds"] * 1000,
                "selector": selector}
        try:
            result = await _evaluate(
                tab, cdp, f"({_ROUTINE})({json.dumps(args)})")
        except _Failed as e:
            url = await _current_url(tab, deadline)
            text = str(e)
            if url != start_url or "navigated" in text or "destroyed" in text:
                raise Navigated(f"the page navigated while settling (now at "
                                f"{url}); {skipped}")
            raise RuntimeError(f"settle failed: {text}")
        if result.get("invalid"):
            raise v.ValidationError(
                f"settle.selector {selector!r} is not a valid CSS selector")
        if not result.get("missing"):
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise state.DeadlineExpired(f"settle selector {selector!r} not found")
        await asyncio.sleep(min(0.1, remaining))
    state.waiting(None)
    notices = []
    if result["stopped"] == "time":
        notices.append(time_notice(timeout_seconds))
    elif result["stopped"] == "max_scrolls":
        notices.append(scrolls_notice(options["max_scrolls"]))
    if result["unscrollable"]:
        notices.append(unscrollable_notice(selector))
    if result["busy"]:
        notices.append(busy_notice(
            max(options["max_wait_per_scroll_seconds"],
                options["idle_ms"] / 1000), result["busy"]))
    if result["pending"]:
        notices.append(images_notice(result["pending"],
                                     options["image_wait_seconds"]))
    return notices
