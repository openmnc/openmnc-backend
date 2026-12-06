"""Deploy hook contract: a CMS rebuild is requested without exposing failures to callers."""

import asyncio
import unittest
from unittest.mock import patch

import httpx

import webhook_service


class DeployHookTests(unittest.TestCase):
    def test_posts_to_render_configured_vercel_hook(self):
        requests = []

        def respond(request):
            requests.append(request)
            return httpx.Response(200)

        transport = httpx.MockTransport(respond)
        real_client = httpx.AsyncClient
        with patch.object(webhook_service, "VERCEL_DEPLOY_HOOK_URL", "https://example.test/deploy"), patch.object(
            webhook_service.httpx,
            "AsyncClient",
            side_effect=lambda **kwargs: real_client(transport=transport, **kwargs),
        ):
            result = asyncio.run(webhook_service.trigger_deploy_hook("Blog Updated: sample"))

        self.assertTrue(result)
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].method, "POST")
        self.assertEqual(str(requests[0].url), "https://example.test/deploy")
        self.assertIn(b"Blog Updated: sample", requests[0].content)

    def test_hook_failure_does_not_raise_into_cms(self):
        transport = httpx.MockTransport(lambda request: httpx.Response(503))
        real_client = httpx.AsyncClient
        with patch.object(webhook_service, "VERCEL_DEPLOY_HOOK_URL", "https://example.test/deploy"), patch.object(
            webhook_service.httpx,
            "AsyncClient",
            side_effect=lambda **kwargs: real_client(transport=transport, **kwargs),
        ):
            result = asyncio.run(webhook_service.trigger_deploy_hook("Job Opening Deleted: sample"))

        self.assertFalse(result)


if __name__ == "__main__":
    unittest.main()
