"""Child for the leftovers exit test (D55): import the plugin (registers
the exit handler), open a browser, print its pid and singleton folder,
wait for the parent's ack, exit normally."""
import json
import sys

import browser_tools as bt
import zendriver_tools_state as state

r = bt.browser_open(url=sys.argv[1])
if not r.is_success:
    print(json.dumps({"error": str(r)}), flush=True)
    sys.exit(1)
print(json.dumps({"pid": state.handle.pid,
                  "singleton": state.leftovers.singleton}), flush=True)
input()  # parent checks the record before allowing exit
