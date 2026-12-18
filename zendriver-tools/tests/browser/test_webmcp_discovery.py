"""WebMCP registration notices on standalone page loads in real Chrome."""
import json

import pytest

import browser_tools as bt
from zendriver_tools_format import untrusted_line

pytestmark = pytest.mark.browser

ONE = "[1 WebMCP tool registered. Call browser_webmcp_list() for details.]"


def lines(result):
    assert result.is_success, result
    return str(result).splitlines()


def test_open_reports_count_across_frames_without_site_metadata(fixture_server):
    url = fixture_server + "/webmcp_main.html"
    # Two frames declare "echo". Both registrations count.
    assert lines(bt.browser_open(url=url)) == [
        untrusted_line(url), f"t1 | {url} | WebMCP Main | throwaway",
        "[5 WebMCP tools registered. Call browser_webmcp_list() for details.]"]
    listed = json.loads(lines(bt.browser_webmcp_list())[-1])
    assert len(listed) == 5 and sum(t["name"] == "echo" for t in listed) == 2


def test_navigate_starts_browser_and_reports_final_destination(fixture_server):
    url = fixture_server + "/webmcp_instant.html"
    assert lines(bt.browser_navigate(url=fixture_server + "/__redirect_webmcp")) == [
        untrusted_line(url), bt.STARTED_NOTICE, f"t1 | {url} | WebMCP Instant", ONE]
    empty = fixture_server + "/webmcp_empty.html"
    assert lines(bt.browser_navigate(url=empty)) == [
        untrusted_line(empty), f"t1 | {empty} | WebMCP Empty"]
    assert lines(bt.browser_navigate(url=url)) == [
        untrusted_line(url), f"t1 | {url} | WebMCP Instant", ONE]


def test_each_tab_reports_its_own_registrations(fixture_server):
    base = fixture_server
    assert lines(bt.browser_open(url=base + "/webmcp_instant.html"))[-1] == ONE
    empty = base + "/webmcp_empty.html"
    assert lines(bt.browser_open(url=empty, new_tab=True)) == [
        untrusted_line(empty), f"t2 | {empty} | WebMCP Empty | throwaway"]
    url = base + "/webmcp_two_children.html"
    assert lines(bt.browser_open(url=url, new_tab=True)) == [
        untrusted_line(url), f"t3 | {url} | WebMCP Two Children | throwaway",
        "[2 WebMCP tools registered. Call browser_webmcp_list() for details.]"]


def test_fragment_navigation_reflects_registration_changes(fixture_server):
    url = fixture_server + "/webmcp_main.html"
    lines(bt.browser_open(url=url))
    lines(bt.browser_eval(script="window.__abortEcho(); window.__removeIframe();true"))
    assert lines(bt.browser_navigate(url=url + "#changed"))[-1] == (
        "[2 WebMCP tools registered. Call browser_webmcp_list() for details.]")


def test_disabled_webmcp_keeps_original_response(fixture_server):
    url = fixture_server + "/webmcp_main.html"
    assert lines(bt.browser_open(url=url, webmcp=False)) == [
        untrusted_line(url), f"t1 | {url} | WebMCP Main | throwaway"]
    assert lines(bt.browser_navigate(url=url + "#off")) == [
        untrusted_line(url + "#off"), f"t1 | {url}#off | WebMCP Main"]


def test_scripted_goto_keeps_its_url_result(fixture_server):
    url = fixture_server + "/webmcp_instant.html"
    result = lines(bt.browser_run(script={
        "steps": [{"goto": url, "as": "dest"}], "result": "dest"}))
    assert json.loads(result[-1])["result"] == url
    assert all("browser_webmcp_list" not in line for line in result)


def test_tools_can_appear_after_a_quiet_open(fixture_server):
    url = fixture_server + "/webmcp_empty.html"
    assert lines(bt.browser_open(url=url)) == [
        untrusted_line(url), f"t1 | {url} | WebMCP Empty | throwaway"]
    # Register only after the response, independent of machine speed.
    lines(bt.browser_eval(script="""window.called = false;
        document.modelContext.registerTool({
          name:'later', description:'Test late registration',
          inputSchema:{type:'object',properties:{}},
          execute: async () => {window.called=true;return {content:[]}}
        });true"""))
    assert lines(bt.browser_navigate(url=url + "#next"))[-1] == ONE
    assert json.loads(lines(bt.browser_webmcp_list())[-1])[0]["name"] == "later"
    assert lines(bt.browser_eval(script="window.called"))[-1] == "false"
