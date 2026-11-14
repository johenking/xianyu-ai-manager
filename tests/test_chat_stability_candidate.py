import ast
import unittest

from ops.chat_stability_candidate import graft, verify_database_dependencies


class CandidateGraftTests(unittest.TestCase):
    def test_selected_function_changes_without_copying_unrelated_dirty_code(self):
        base = "import math\ndef chosen():\n    return 'old'\ndef keep():\n    return 'production'\n"
        source = "import os\ndef chosen():\n    return 'new'\ndef keep():\n    return 'dirty'\n"
        result = graft(base, source, {"chosen"})
        namespace = {}
        exec(result, namespace)
        self.assertEqual(namespace["chosen"](), "new")
        self.assertEqual(namespace["keep"](), "production")
        self.assertTrue(result.startswith("import math"))
        self.assertNotIn("import os", result)

    def test_explicit_method_and_exception_additions_preserve_other_methods(self):
        base = "class XianyuLive:\n    def kept(self):\n        return 'production'\n    def changed(self):\n        return 'old'\n"
        source = (
            "class CustomerMessageOutcomeUnknown(RuntimeError):\n    pass\n"
            "class XianyuLive:\n    def kept(self):\n        return 'dirty'\n"
            "    def changed(self):\n        return self.added()\n    def added(self):\n        return 'new'\n"
        )
        result = graft(base, source, {"XianyuLive.changed", "XianyuLive.added"},
                       new_classes=("CustomerMessageOutcomeUnknown",))
        namespace = {}
        exec(result, namespace)
        live = namespace["XianyuLive"]()
        self.assertEqual(live.changed(), "new")
        self.assertEqual(live.kept(), "production")
        self.assertTrue(issubclass(namespace["CustomerMessageOutcomeUnknown"], RuntimeError))

    def test_new_route_helpers_are_defined_before_main_entrypoint(self):
        base = "def kept():\n    return 1\nif __name__ == '__main__':\n    main()\n"
        source = "def added():\n    return 2\n"
        result = graft(base, source, {"added"})
        tree = ast.parse(result)
        self.assertIsInstance(tree.body[-1], ast.If)
        self.assertEqual(tree.body[-2].name, "added")

    def test_missing_production_database_helper_is_rejected_before_build(self):
        database = "class DBManager:\n    def commit_validated_client_renewal(self):\n        return True\n"
        reply = "def _save_login_against_snapshot():\n    return db_manager.unpublished_helper()\n"
        with self.assertRaisesRegex(ValueError, "candidate dependency missing"):
            verify_database_dependencies(database, reply)

    def test_direct_database_dependencies_are_available_in_candidate(self):
        database = (
            "class DBManager:\n    def commit_validated_client_renewal(self):\n        return self.known()\n"
            "    def known(self):\n        return True\n"
        )
        reply = "def _save_login_against_snapshot():\n    return db_manager.known()\n"
        verify_database_dependencies(database, reply)


if __name__ == "__main__":
    unittest.main()
