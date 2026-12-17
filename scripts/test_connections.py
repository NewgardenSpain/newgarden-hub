"""Ejecutar con python -m unittest scripts.test_connections, sin red ni base de datos."""
import unittest
from unittest.mock import MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from hub.connections import install_connections


class Connections(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        self.pool = MagicMock()
        install_connections(app, self.pool, MagicMock(), MagicMock())
        self.client = TestClient(app)

    def test_credentials_are_not_stored_in_the_hub(self):
        body = dict(code='XX', domain='sample.myshopify.com', method='token', edit=False, token='dummy')
        reply = self.client.post('/api/store-connection', json=body, headers={'X-Hub-Editor': '1'})
        self.assertEqual(reply.status_code, 410)
        self.assertNotIn('dummy', reply.text)
        self.pool.connection.assert_not_called()
