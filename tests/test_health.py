"""Async unit tests for the Render HTTP health-check server."""

import unittest

import aiohttp

from bot.health import HealthServer


class HealthServerTests(unittest.IsolatedAsyncioTestCase):
    async def test_health_endpoints_respond_200(self) -> None:
        server = HealthServer(host="127.0.0.1", port=0)
        await server.start()
        try:
            self.assertIsNotNone(server.bound_port)
            base_url = f"http://127.0.0.1:{server.bound_port}"

            async with aiohttp.ClientSession() as client:
                async with client.get(f"{base_url}/") as resp:
                    self.assertEqual(resp.status, 200)
                    payload = await resp.json()
                    self.assertEqual(payload["status"], "ok")
                    self.assertEqual(payload["bot"], "starting")

                server.set_bot_username("dailyroutezzbot")

                async with client.get(f"{base_url}/healthz") as resp:
                    self.assertEqual(resp.status, 200)
                    payload = await resp.json()
                    self.assertEqual(payload["bot"], "@dailyroutezzbot")

                async with client.head(f"{base_url}/healthz") as head_resp:
                    self.assertEqual(head_resp.status, 200)
        finally:
            await server.stop()
            self.assertIsNone(server.bound_port)


if __name__ == "__main__":
    unittest.main()
