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


def scrolls_notice(max_scrolls):
    return (f"[Settle stopped after {max_scrolls} scrolls (max_scrolls) before "
            f"reaching the bottom of the page. Raise settle.max_scrolls.]")


def busy_notice(seconds, scrolls):
    return (f"[Settle: the page was still loading after {seconds} s "
            f"(max_wait_per_scroll_seconds) at {scrolls} "
            f"scroll{'' if scrolls == 1 else 's'}. Raise "
            f"settle.max_wait_per_scroll_seconds.]")


def images_notice(count, seconds):
    return (f"[Settle: {count} image{' had' if count == 1 else 's had'} not "
            f"loaded after {seconds} s (image_wait_seconds). Raise "
            f"settle.image_wait_seconds.]")


def _number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value) or value < 0:
        raise v.ValidationError(
            f"settle.{name} must be a number of 0 or more (default "
            f"{DEFAULTS[name]}, no upper limit)")
    return value


def check_settle(value):
    """None for no settling (false, or not given); otherwise the full
    options, defaults filled in. Raises v.ValidationError."""
    if value is None or value is False:
        return None
    if value is True:
        return dict(DEFAULTS)
    if not isinstance(value, dict):
        raise v.ValidationError(_RULE)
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


# Runs in the page. Returns {missing: true} when the selector matches
# nothing, else {stopped: "bottom" | "max_scrolls" | "time", scrolls,
# busy: the scrolls whose wait reached per_scroll_ms while resources kept
# finishing, pending: the images still loading when image_ms ran out}.
_ROUTINE = r"""async (o) => {
  const now = () => performance.now();
  const end = now() + o.budget_ms;
  const left = () => end - now();
  const sleep = (ms) => new Promise((r) => setTimeout(r, Math.max(0, ms)));
  const frame = () => new Promise((r) => requestAnimationFrame(() => r()));
  const el = o.selector === null ? null : document.querySelector(o.selector);
  if (o.selector !== null && !el) return {missing: true};
  const root = document.scrollingElement || document.documentElement;
  const top = () => el ? el.scrollTop : window.scrollY;
  const setTop = (y) => {
    if (el) el.scrollTop = y; else window.scrollTo(window.scrollX, y); };
  const height = () => el ? el.scrollHeight : Math.max(
    root.scrollHeight, document.body ? document.body.scrollHeight : 0);
  const view = () => el ? el.clientHeight : window.innerHeight;
  const atBottom = () => top() + view() >= height() - 2;
  let count = 0, observer = null;
  try {
    observer = new PerformanceObserver((l) => { count += l.getEntries().length; });
    observer.observe({type: "resource"});
  } catch (e) { observer = null; }
  // After a scroll that moved: let scroll handlers and IntersectionObservers
  // run. Then wait until no new resource has finished for idle_ms, or
  // per_scroll_ms at most.
  // Returns true when the wait reached per_scroll_ms (not the budget)
  // while new resources kept finishing.
  const quiet = async (moved) => {
    if (moved) await Promise.race([frame().then(frame), sleep(100)]);
    const capped = o.per_scroll_ms <= left();
    const stop = now() + Math.min(o.per_scroll_ms, Math.max(0, left()));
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
  let busy = 0, pending = 0;
  try {
    // Let the page's observers see the starting view before it scrolls
    // away: lazy content already in view loads too.
    await Promise.race([frame().then(frame), sleep(100)]);
    for (;;) {
      if (left() <= 0) { stopped = "time"; break; }
      if (flat >= 2) break;
      if (scrolls >= o.max_scrolls) { stopped = "max_scrolls"; break; }
      const before = top();
      setTop(before + Math.max(1, view()));
      scrolls++;
      if (await quiet(top() !== before)) busy++;
      const h = height();
      if (h > last) { last = h; flat = 0; }
      else if (atBottom()) flat++;
    }
    if (stopped !== "time") {
      const stop = now() + Math.min(o.image_ms, Math.max(0, left()));
      const loading = () => [...document.images].filter((i) => !i.complete);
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
  return {stopped, scrolls, busy, pending};
}"""


async def _evaluate(tab, cdp, expression):
    ro, exc = await tab.send(cdp.runtime.evaluate(
        expression=expression, await_promise=True, return_by_value=True,
        allow_unsafe_eval_blocked_by_csp=True))
    if exc is not None:
        obj = getattr(exc, "exception", None)
        detail = getattr(obj, "description", None) or exc.text
        raise RuntimeError(f"settle failed: {detail}")
    return ro.value


async def settle(tab, cdp, options, deadline, timeout_seconds):
    """Settle the page with `options` (from check_settle) within the call's
    `deadline` (time.monotonic()), keeping RESERVE_SECONDS for the read.
    Returns the notices to show, a list of strings. A selector that matches
    nothing is waited for, like every lookup, until the deadline."""
    selector = options["selector"]
    if selector is not None:
        state.waiting(f"settle selector {selector!r} not found")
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
        result = await _evaluate(
            tab, cdp, f"({_ROUTINE})({json.dumps(args)})")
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
    if result["busy"]:
        notices.append(busy_notice(options["max_wait_per_scroll_seconds"],
                                   result["busy"]))
    if result["pending"]:
        notices.append(images_notice(result["pending"],
                                     options["image_wait_seconds"]))
    return notices
