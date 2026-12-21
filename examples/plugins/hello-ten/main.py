"""Hello TEN — the smallest useful plugin.

Runs in its own process. It can only call the API below; it never sees the TEN
app, a session secret, or keyboard/mouse input.
"""


def register(api):
    def refresh(_action="", _values=None):
        status = api.vm.status()
        state = status.get("guest_state") or status.get("session_state")
        api.log(f"session state: {state}")

    api.ui.register_page(
        "Hello TEN",
        "Session and storage, read through the permission-gated plugin API.",
        [
            {"type": "label", "text": "This panel is rendered by TEN, not by the plugin."},
            {"type": "button", "text": "Log session state", "action": "refresh"},
            {"type": "button", "text": "Log QCOW2 library", "action": "disks"},
        ],
    )

    def on_action(action, _values):
        if action == "refresh":
            refresh()
        elif action == "disks":
            for disk in api.storage.list_qcow2()["disks"]:
                api.log(f"{disk['name']}: {disk['virtual_size_gb']:.1f} GB")

    api.on_action(on_action)
    api.log("hello-ten registered")
