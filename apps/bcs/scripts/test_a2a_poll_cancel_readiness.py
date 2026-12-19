"""Polling cancellation must wait for BCS to query the admitted remote Task."""
import json
from pathlib import Path
import sys
import unittest
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent / "e2e-test"))
from a2a_chat_gateway_story import DeliveryPeer
from http.server import ThreadingHTTPServer
import threading


class PollCancelReadiness(unittest.TestCase):
    def test_task_creation_does_not_signal_poll_tracking(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), DeliveryPeer) as peer:
            peer.gateway_path = "/a2a/agents/poll-bot"
            peer.gateway_token = "test"
            peer.messages = []
            peer.polled = threading.Event()
            thread = threading.Thread(target=peer.serve_forever, daemon=True)
            thread.start()

            def request(method, params):
                body = {"jsonrpc": "2.0", "id": "request", "method": method, "params": params}
                call = Request(f"http://127.0.0.1:{peer.server_port}{peer.gateway_path}", data=json.dumps(body).encode(),
                               headers={"A2A-Version": "1.0", "Authorization": "Bearer test"})
                with urlopen(call, timeout=5) as response:
                    return json.load(response)["result"]

            try:
                sent = request("SendMessage", {"message": {"parts": [{"text": "cancel me"}]}})
                self.assertFalse(peer.polled.is_set())
                task = request("GetTask", {"id": sent["task"]["id"]})
                self.assertEqual(task, sent["task"])
                self.assertTrue(peer.polled.is_set())
            finally:
                peer.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main()
