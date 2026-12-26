"""The host selects profile/actor; native reviews remain the grant authority."""
import sqlite3
import unittest

from fastapi import HTTPException

import workspace_store as store
from engine_v2 import grant_store


class ScopeTests(unittest.TestCase):
    def setUp(self):
        self.connection = sqlite3.connect(':memory:')
        self.connection.row_factory = sqlite3.Row
        self.addCleanup(self.connection.close)
        store.schema(self.connection)
        grant_store.schema(self.connection)
        self.other = store.create(self.connection, 'Other project')['id']
        self.connection.commit()

    def resolve(self, project_id='personal', profile='primary', actor='fixture'):
        return store.resolve_v1_scope(self.connection, project_id,
                                     profile_id=profile, actor_id=actor)

    def test_scope_comes_from_host_not_project_selection(self):
        scope = self.resolve(self.other, 'secondary', 'fixture-owner')
        self.assertEqual(scope.profile_id, 'secondary')
        self.assertEqual(scope.actor_id, 'fixture-owner')
        self.assertEqual(scope.project_id, self.other)
        with self.assertRaises(HTTPException) as error:
            self.resolve('missing')
        self.assertEqual(error.exception.status_code, 404)

    def test_review_changes_only_its_own_permission_snapshot(self):
        a, b = self.resolve(), self.resolve(self.other)
        review = grant_store.review(self.connection, project_id='personal',
                                    server_id='fixture', tool_name='read',
                                    schema_digest='1'*64, connector_revision='r1', risk='read')
        c = self.resolve()
        self.assertNotEqual(a.permission_version, c.permission_version)
        self.assertEqual(b, self.resolve(self.other))
        grant_store.revoke(self.connection, 'personal', 'fixture', 'read',
                           review.review.revision)
        self.assertNotEqual(c.permission_version, self.resolve().permission_version)
        self.assertEqual(b, self.resolve(self.other))

    def test_builtin_permission_change_but_not_title_changes_snapshot(self):
        a = self.resolve()
        self.connection.execute("UPDATE projects SET name='New title' WHERE id='personal'")
        self.assertEqual(a, self.resolve())
        self.connection.execute("""UPDATE projects SET settings=json_set(settings,
                                    '$.plugins',json('["files"]')) WHERE id='personal'""")
        self.assertNotEqual(a.permission_version, self.resolve().permission_version)
        self.assertNotEqual(self.resolve(profile='primary'), self.resolve(profile='secondary'))
