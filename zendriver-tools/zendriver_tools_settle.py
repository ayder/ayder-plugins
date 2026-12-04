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


def instead_notice(scroller):
    """The window does not move, so settle scrolled the page's real
    scroller (D54); named so the agent can set it and skip the check."""
    return (f'[Settle: the window does not scroll; "{scroller}" was scrolled '
            f'instead. Set settle.selector to "{scroller}".]')


def unscrollable_notice(selector, scroller=None):
    what = ("the window does not scroll" if selector is None
            else f"{selector!r} does not scroll")
    if scroller:
        return (f"[Settle: nothing could be scrolled ({what}). {scroller} "
                f'scrolls: set settle.selector to "{scroller}".]')
    return (f"[Settle: nothing could be scrolled ({what}). If the content "
            f"sits in a scrollable panel, set settle.selector to it.]")


def busy_notice(seconds, scrolls):
    return (f"[Settle: the page was still loading after {seconds:g} s "
            f"(max_wait_per_scroll_seconds) at {_s(scrolls, 'scroll')}. Raise "
            f"settle.max_wait_per_scroll_seconds.]")


def frameless_notice(seconds, at_start, scrolls, hidden):
    """No frame came within the per-scroll wait (advice-5, spec §6): lazy
    content may be missing. The starting view is not counted as a
    scroll."""
    where = (["for the starting view"] if at_start else []) + (
        [f"after {_s(scrolls, 'scroll')}"] if scrolls else [])
    # A longer wait does not help a hidden tab, so it is not suggested.
    advice = (" The tab was hidden, and Chrome draws no frames for a hidden "
              "tab." if hidden else
              " Raise settle.max_wait_per_scroll_seconds.")
    return (f"[Settle: the page drew no frame within {seconds:g} s "
            f"(max_wait_per_scroll_seconds) {' and '.join(where)}; content "
            f"that loads when scrolled into view may be missing.{advice}]")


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


# Runs in an isolated world of the page's main frame (D54). Returns
# {invalid: true} for a selector that is not valid CSS, {missing: true}
# when it matches nothing, else {stopped: "bottom" | "max_scrolls" |
# "time", scrolls, busy: the scrolls whose wait reached its cap while
# resources kept finishing, pending: the rendered images still loading
# when image_ms ran out, unscrollable: "window" or "element" when nothing
# could be scrolled, scroller: the page's scroller to suggest as
# settle.selector, instead: the scroller settled in place of a window that
# does not move, frameless_start: no frame came for the starting view,
# frameless: the scrolls that moved after which no frame came, hidden: the
# page was not visible when a frame did not come}. scroller and instead
# are plain names or null.
_ROUTINE = r"""async (o) => {
  const now = () => performance.now();
  const end = now() + o.budget_ms;
  const left = () => end - now();
  const sleep = (ms) => new Promise((r) => setTimeout(r, Math.max(0, ms)));
  // An idle_ms above per_scroll_ms raises the cap to it (review M2).
  const cap = Math.max(o.per_scroll_ms, o.idle_ms);
  // Resolves true once the page has drawn a frame and told its
  // IntersectionObservers about it: a new observer's first entry comes in
  // that frame's notify task, after the scroll handlers ran. Then one more
  // task, since Chrome does not tell observers in the order they were made
  // (advice-5). Resolves false when no frame came within ms. Under load
  // Chrome may draw no frame for 400 ms and more early on; a hidden tab
  // draws none.
  const rendered = (ms) => new Promise((r) => {
    let io = null, timer = null;
    const done = (v) => {
      clearTimeout(timer);
      if (io) io.disconnect();
      if (v) setTimeout(() => r(true), 0); else r(false);
    };
    timer = setTimeout(() => done(false), Math.max(0, ms));
    try {
      io = new IntersectionObserver(() => done(true));
      io.observe(document.documentElement);
    } catch (e) { done(false); }
  });
  // Waits for that frame, up to the cap and the time left. False when none
  // came. A page that is not visible is waited for once, not at every
  // scroll: after its first miss it counts as drawing none.
  let dead = false, hidden = false;
  const frameSeen = async () => {
    if (dead) return false;
    if (left() <= 0) return true;   // the time notice says it
    if (await rendered(Math.min(cap, left()))) return true;
    if (document.visibilityState !== "visible") dead = hidden = true;
    return false;
  };
  // Where no frame came: the starting view, and the scrolls that moved.
  let frameless_start = false, frameless = 0;
  let el = null;
  if (o.selector !== null) {
    try { el = document.querySelector(o.selector); }
    catch (e) { return {invalid: true}; }
    if (!el) return {missing: true};
  }
  const root = document.scrollingElement || document.documentElement;
  // What settle scrolls: the window, or an element. "instant": a page with
  // CSS smooth scrolling is not animated (review M1); in the isolated world
  // scrollTo is Chrome's own, whatever the page replaced (D54).
  const win = {
    top: () => window.scrollY,
    setTop: (y) => window.scrollTo({top: y, behavior: "instant"}),
    height: () => Math.max(root.scrollHeight,
                           document.body ? document.body.scrollHeight : 0),
    view: () => window.innerHeight};
  const of = (e) => ({
    top: () => e.scrollTop,
    setTop: (y) => e.scrollTo({top: y, behavior: "instant"}),
    height: () => e.scrollHeight,
    view: () => e.clientHeight});
  const atBottom = (t) => t.top() + t.view() >= t.height() - 2;
  // Whether the target can scroll at all, by size: its content is taller
  // than its view (review R1).
  const fits = (t) => t.height() <= t.view() + 2;
  const scrolls_ = (e) =>
    ["auto", "scroll", "overlay"].includes(getComputedStyle(e).overflowY);
  // The largest element (a third of the window's height or more) whose
  // content overflows and may scroll: an app layout's panel (review R3).
  const largest = () => [...document.querySelectorAll("*")].filter((e) =>
    e.scrollHeight > e.clientHeight + 2
    && e.clientHeight >= window.innerHeight / 3 && scrolls_(e))
    .sort((a, b) => b.clientHeight * b.clientWidth
                    - a.clientHeight * a.clientWidth)[0] || null;
  // The page's real scroller when the window does not move: the body if it
  // scrolls content taller than its box, otherwise the largest panel.
  const scroller = () => {
    const b = document.body;
    if (b && b.scrollHeight > b.clientHeight + 2 && scrolls_(b)) return b;
    return largest();
  };
  // A selector for a notice: body, html, #id or tag.class, and only from
  // plain names, so page text cannot be written into the notice.
  const plain = (s) => /^[A-Za-z][A-Za-z0-9_-]{0,39}$/.test(s);
  const describe = (e) => !e ? null
    : e === document.body ? "body" : e === document.documentElement ? "html"
    : e.id && plain(e.id) ? "#" + e.id
    : e.tagName.toLowerCase()
      + [...e.classList].filter(plain).slice(0, 1).map((c) => "." + c).join("");
  let count = 0, observer = null;
  try {
    observer = new PerformanceObserver((l) => { count += l.getEntries().length; });
    observer.observe({type: "resource"});
  } catch (e) { observer = null; }
  // After a scroll that moved: wait for the frame that runs the scroll
  // handlers and tells the IntersectionObservers (advice-5). Then wait until no new resource has finished for idle_ms, or cap
  // at most. Returns true when the wait reached the cap (not the budget)
  // while new resources kept finishing.
  const quiet = async (moved) => {
    if (moved && !(await frameSeen())) frameless++;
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
  // Every target scrolled, with its starting position, to restore.
  const started = [];
  let busy = 0;
  // Scrolls t a view at a time until two rounds in a row neither grow the
  // page nor move the view further down (at the bottom, or stuck), or a
  // limit is reached. blocked: no scroll moved it although, by size, it is
  // not at its bottom, or its content fits its view.
  const run = async (t) => {
    started.push([t, t.top()]);
    let scrolls = 0, flat = 0, last = t.height(), stopped = "bottom";
    let grew = false, stuck = false, advanced = false;
    for (;;) {
      if (left() <= 0) { stopped = "time"; break; }
      if (flat >= 2) break;
      if (scrolls >= o.max_scrolls) {
        // At the bottom, or stuck there, of a page that did not grow: no
        // notice (review L2).
        if (!((atBottom(t) || stuck) && !grew)) stopped = "max_scrolls";
        break;
      }
      const before = t.top();
      t.setTop(before + Math.max(1, t.view()));
      scrolls++;
      if (await quiet(t.top() !== before)) busy++;
      // Judged after the wait: a page that puts the scroll back is stuck.
      stuck = t.top() <= before;
      if (!stuck) advanced = true;
      const h = t.height();
      grew = h > last;
      if (grew) { last = h; flat = 0; }
      else if (atBottom(t) || stuck) flat++;
    }
    const blocked = !advanced && (fits(t) || (scrolls > 0 && !atBottom(t)));
    return {stopped, scrolls, blocked};
  };
  let result = null, unscrollable = null, named = null, instead = null;
  let pending = 0;
  try {
    // Let the page's observers see the starting view before it scrolls
    // away: lazy content already in view loads too.
    frameless_start = !(await frameSeen());
    if (el) {
      result = await run(of(el));
      if (result.blocked) {
        // Only the element given is scrolled; the page's scroller is named
        // as advice, not picked for the agent.
        unscrollable = "element";
        const s = scroller();
        named = s && s !== el ? describe(s) : null;
      }
    } else {
      result = await run(win);
      if (result.blocked) {
        const s = scroller();
        if (s && result.stopped !== "time") {
          // The window does not move: settle the page's real scroller.
          const again = await run(of(s));
          if (again.blocked) {
            unscrollable = "window";
          } else {
            instead = describe(s);
          }
          result = again;
        } else if (s) {
          unscrollable = "window";
          named = describe(s);
        } else if (!fits(win)) {
          unscrollable = "window";
        }
      }
    }
    if (result.stopped !== "time") {
      const stop = now() + Math.min(o.image_ms, Math.max(0, left()));
      // Images with no rendered box (inside display:none) never start
      // loading; they are not waited for (review L5).
      const loading = () => [...document.images].filter(
        (i) => !i.complete && i.getClientRects().length > 0);
      while (loading().length) {
        if (now() >= stop) {
          if (left() <= 0) result.stopped = "time";
          else pending = loading().length;
          break;
        }
        await sleep(Math.min(50, stop - now()));
      }
    }
  } finally {
    for (const [t, y] of started.reverse()) t.setTop(y);
    if (observer) observer.disconnect();
  }
  return {stopped: result.stopped, scrolls: result.scrolls, busy, pending,
          unscrollable, scroller: named, instead, frameless_start, frameless,
          hidden};
}"""


async def _world(tab, cdp):
    """An isolated world of the main frame, where the routine sees Chrome's
    own scrollTo, timers and observers, whatever the page's scripts
    replaced, and the page cannot see the routine (D54)."""
    from zendriver.core.connection import ProtocolException
    try:
        tree = await tab.send(cdp.page.get_frame_tree())
        return await tab.send(cdp.page.create_isolated_world(
            frame_id=tree.frame.id_, world_name="zendriver-tools-settle"))
    except ProtocolException as e:
        raise _Failed((e.message or "error").strip().split("\n")[0])


async def _evaluate(tab, cdp, expression, world):
    from zendriver.core.connection import ProtocolException
    try:
        ro, exc = await tab.send(cdp.runtime.evaluate(
            expression=expression, context_id=world, await_promise=True,
            return_by_value=True, allow_unsafe_eval_blocked_by_csp=True))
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
    world = None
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
            # One world per settle call; a new one only after a failure.
            if world is None:
                world = await _world(tab, cdp)
            result = await _evaluate(
                tab, cdp, f"({_ROUTINE})({json.dumps(args)})", world)
        except _Failed as e:
            world = None
            url = await _current_url(tab, deadline)
            text = str(e)
            if (url != start_url or "navigated" in text or "destroyed" in text
                    or "Cannot find context" in text):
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
    if result["instead"]:
        notices.append(instead_notice(result["instead"]))
    if result["unscrollable"]:
        notices.append(unscrollable_notice(selector, result["scroller"]))
    if result["busy"]:
        notices.append(busy_notice(
            max(options["max_wait_per_scroll_seconds"],
                options["idle_ms"] / 1000), result["busy"]))
    if result["frameless_start"] or result["frameless"]:
        notices.append(frameless_notice(
            max(options["max_wait_per_scroll_seconds"],
                options["idle_ms"] / 1000), result["frameless_start"],
            result["frameless"], result["hidden"]))
    if result["pending"]:
        notices.append(images_notice(result["pending"],
                                     options["image_wait_seconds"]))
    return notices
