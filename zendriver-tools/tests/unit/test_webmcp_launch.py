"""AC-W13: the launch flags open_work's config carries for the webmcp option."""
import zendriver_tools_browser as zb


def test_enable_flag_for_omitted_and_true():
    for w in (None, True):
        cfg = zb.make_open_config("/fake/chrome", "/tmp/dir", True, w)
        args = cfg()
        assert "--enable-features=WebMCP" in args
        assert not any(a.startswith("--disable-features=") and "WebMCP" in a
                       for a in args)


def test_disable_flag_false_merged_single_switch():
    cfg = zb.make_open_config("/fake/chrome", "/tmp/dir", True, False)
    args = cfg()
    assert "--enable-features=WebMCP" not in args
    dis = [a for a in args if a.startswith("--disable-features=")]
    assert len(dis) == 1
    assert "WebMCP" in dis[0]
    assert "IsolateOrigins" in dis[0] and "site-per-process" in dis[0]


def test_flags_same_for_persistent_directory():
    cfg = zb.make_open_config("/fake/chrome", "/tmp/persistent", True, True)
    assert "--enable-features=WebMCP" in cfg()
    cfgFalse = zb.make_open_config("/fake/chrome", "/tmp/persistent", True, False)
    assert any("WebMCP" in a for a in cfgFalse()
               if a.startswith("--disable-features="))


def test_chrome_gets_at_least_ten_seconds_to_answer():
    """zendriver's default (10 tries, 0.25 s apart) gives a cold or busy Chrome
    2.5 s; a freshly updated Chrome on a loaded Mac took longer. 40 tries
    (10 s) stay the minimum."""
    for left in (None, 1, 5, 10):
        cfg = zb.make_open_config("/fake/chrome", "/tmp/dir", True, None, left)
        assert cfg.browser_connection_timeout == 0.25
        assert cfg.browser_connection_max_tries == 40, left


def test_connection_tries_grow_with_the_time_left():
    """Spec §2.1 (step 1.11c follow-up): the attempts cover the time left in
    the call's deadline, so timeout_seconds bounds the wait and the deadline
    message names it."""
    for left, tries in ((30, 120), (100.1, 401), (300, 1200)):
        cfg = zb.make_open_config("/fake/chrome", "/tmp/dir", True, None, left)
        assert cfg.browser_connection_max_tries == tries, left


def test_starts_with_desktop_window_size():
    for headless in (True, False):
        args = zb.make_open_config("/fake/chrome", "/tmp/dir", headless, None)()
        assert "--window-size=1920,1080" in args
