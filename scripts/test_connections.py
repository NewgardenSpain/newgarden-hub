"""Ejecutar con python -m unittest scripts.test_connections, sin red ni base de datos."""
import unittest
from unittest.mock import MagicMock

from fastapi import HTTPException
from fastapi.testclient import TestClient
from fastapi import FastAPI

from hub.connections import install_connections


class Connections(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        pool = MagicMock()
        self.sql = pool.connection.return_value.__enter__.return_value.execute
        self.sql.return_value.fetchone.return_value = None
        self.token = MagicMock(return_value='simulated')
        self.graphql = MagicMock(return_value={'shop': {'myshopifyDomain': 'sample.myshopify.com'}})
        install_connections(app, pool, self.token, self.graphql)
        self.client = TestClient(app)
        self.body = dict(code='XX', domain='sample.myshopify.com', method='token', edit=False, token='dummy')

    def send(self, **changes):
        return self.client.post('/api/store-connection', json={**self.body, **changes}, headers={'X-Hub-Editor':'1'})

    def test_create(self):
        self.assertEqual(self.send().json(), {'code':'XX'})
        self.assertIn('INSERT INTO stores', self.sql.call_args.args[0])
        self.assertEqual(self.sql.call_args.args[1][-1].obj, {'admin_token':'dummy'})

    def test_rotate(self):
        self.sql.return_value.fetchone.return_value = ('sample.myshopify.com', {'credentials_env':'OLD','admin_token':'old','extra':1}, True)
        reply = self.send(edit=True, method='client', client_id='test', client_secret='fake')
        self.assertEqual(reply.json(), {'code':'XX'})
        self.assertEqual(self.sql.call_args.args[1][0].obj, {'extra':1,'client_id':'test','client_secret':'fake'})
        self.assertNotIn('store_locales', str(self.sql.call_args_list))

    def test_duplicate(self):
        self.sql.return_value.fetchone.return_value = ('sample.myshopify.com', {}, True)
        self.assertEqual(self.send().status_code, 409)
        self.assertNotIn('INSERT', str(self.sql.call_args_list))

    def test_invalid(self):
        self.assertEqual(self.send(domain='bad.com/#.myshopify.com').status_code, 400)
        self.assertEqual(self.send(method='client', client_id='test').status_code, 400)
        self.token.assert_not_called()

    def test_rejected(self):
        self.graphql.side_effect = HTTPException(401, 'dummy')
        response = self.send(edit=True)
        self.assertEqual(response.status_code, 422)
        self.assertNotIn('dummy', response.text)
        self.sql.assert_not_called()

    def test_other_shop(self):
        self.assertEqual(self.send(domain='other.myshopify.com').status_code, 422)
        self.sql.assert_not_called()
