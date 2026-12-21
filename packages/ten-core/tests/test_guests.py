from tek_core.guests import OS_IDS_IN_TEST_ORDER


def test_guest_profile_order_is_shared_by_controller_and_runtime():
    assert OS_IDS_IN_TEST_ORDER == (
        "alpine", "ubuntu-server", "arch", "ubuntu-desktop", "linux-mint",
        "fedora", "windows-7", "windows-8.1", "windows-10", "windows-11",
    )
