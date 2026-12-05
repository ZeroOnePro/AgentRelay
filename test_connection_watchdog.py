import unittest
from unittest.mock import patch
import connection_watchdog as watchdog
from connection_watchdog import decide, THRESHOLD, COOLDOWN

class ConnectionWatchdogTests(unittest.TestCase):
    def setUp(self):
        self.state = {"failures": 0, "last_restart": 0}

    def test_healthy_clears_failures(self):
        state, action = decide({"failures": 2, "last_restart": 9}, True, True, True, True, 1000)
        self.assertEqual((state["failures"], action), (0, "healthy"))

    def test_three_consecutive_tunnel_failures(self):
        for index in range(THRESHOLD):
            self.state, action = decide(self.state, True, True, True, False, 1000 + index)
            self.assertEqual(action, "restart_tunnel" if index == THRESHOLD - 1 else "tunnel_unready")
        self.assertEqual(self.state["last_restart"], 1000 + THRESHOLD - 1)

    def test_local_mcp_failure_never_restarts(self):
        state, action = decide({"failures": 2, "last_restart": 0}, True, True, False, False, 1000)
        self.assertEqual((state["failures"], action), (0, "local_mcp_unhealthy"))

    def test_inactive_service_not_started(self):
        for s, t in [(False, True), (True, False), (False, False)]:
            self.assertEqual(decide(self.state, s, t, True, False, 1000)[1], "inactive_skip")

    def test_cooldown(self):
        state = {"failures": THRESHOLD, "last_restart": 1000}
        self.assertEqual(decide(state, True, True, True, False, 1000 + COOLDOWN - 1)[1], "tunnel_unready")
        self.assertEqual(decide(state, True, True, True, False, 1000 + COOLDOWN)[1], "restart_tunnel")

    def test_stateless_normal_termination_not_an_input(self):
        self.assertEqual(decide(self.state, True, True, True, True, 1000)[1], "healthy")

    def test_recovered_before_restart(self):
        with patch("sys.argv", ["watchdog", "--recover"]), patch.object(watchdog, "active", return_value=True), patch.object(watchdog, "local_mcp", return_value=True), patch.object(watchdog, "ready", side_effect=[False, True]), patch.object(watchdog, "load_state", return_value={"failures": 2, "last_restart": 0}), patch.object(watchdog, "save_state"), patch.object(watchdog, "run") as run:
            self.assertEqual(watchdog.main(), 0)
            run.assert_not_called()

    def test_restart_only_tunnel_and_verify(self):
        with patch("sys.argv", ["watchdog", "--recover"]), patch.object(watchdog, "active", return_value=True), patch.object(watchdog, "local_mcp", return_value=True), patch.object(watchdog, "ready", side_effect=[False, False, True]), patch.object(watchdog, "load_state", return_value={"failures": 2, "last_restart": 0}), patch.object(watchdog, "save_state"), patch.object(watchdog, "run", return_value=True) as run:
            self.assertEqual(watchdog.main(), 0)
            run.assert_called_once_with(["systemctl", "--user", "try-restart", watchdog.TUNNEL], 240)

    def test_read_only_never_restarts(self):
        with patch("sys.argv", ["watchdog"]), patch.object(watchdog, "active", return_value=True), patch.object(watchdog, "local_mcp", return_value=True), patch.object(watchdog, "ready", return_value=False), patch.object(watchdog, "load_state", return_value={"failures": 2, "last_restart": 0}), patch.object(watchdog, "save_state") as save, patch.object(watchdog, "run") as run:
            self.assertEqual(watchdog.main(), 1)
            run.assert_not_called()
            save.assert_not_called()

if __name__ == "__main__":
    unittest.main()
