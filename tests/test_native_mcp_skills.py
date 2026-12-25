import json
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from skill_engine import Registry
from native_mcp_skills import load_bindings, connector_key, associations, record_activity
from agent_harness import skill_context, active_skill_context, compact_skill_metadata

ROOT = Path(__file__).resolve().parents[1] / "skills"

def granted(hostid, name, alias="alias"):
    return NS(tool=NS(server_id=hostid, name=name, alias=alias, schema_digest="s"),
              connection_revision="c", grant=NS(revision="g"))

class NativeMCPSkills(unittest.TestCase):
    def setUp(self):
        self.registry = Registry([ROOT], "personal")
        self.bindings = load_bindings(ROOT / "mcp_bindings.json")

    def test_inventory(self):
        expected = {"developer-box":29, "presenton":6, "whatsapp":24,
                    "deepwiki":3, "exa-search":2, "flightmapworld":4}
        self.assertEqual({x["name"]:len(x["tools"]) for x in self.bindings["bindings"]}, expected)
        self.assertEqual(len(self.registry.metadata()), 15)
        for row in self.bindings["bindings"]:
            self.assertEqual(row["sha256"], self.registry.get(row["name"]).digest)
            self.assertEqual(set(row["observed_reviewed_risk"]),set(row["tools"]))

    def test_frozen_tool_names(self):
        expected = {
            "developer-box": "runtime_list repository_list repository_open infrastructure_list deployment_target project_list project_create project_open workspace_list workspace_create workspace_status workspace_inspect workspace_select_runtime dependency_fetch execute_command workspace_check publish_changes verify_pull_request_ci merge_pull_request reconcile_merge reconcile_release release_execute release_verify_external release_rollback cycle_report job_status job_cancel workspace_retire_failed_import workspace_finish",
            "presenton": "upload_files start_standard_presentation list_templates upload_template_assets start_template_generation get_job_status",
            "whatsapp": "wa_status wa_list_chats wa_list_messages wa_get_message wa_search_messages wa_message_context wa_search_across_chats wa_send_text wa_reply wa_list_assets wa_send_document wa_send_image wa_mark_seen wa_schedule_message wa_cancel_scheduled wa_list_scheduled wa_operation_status wa_list_group_members wa_search_contacts wa_resolve_contact wa_participant_messages wa_group_activity wa_find_mentions wa_conversation_evidence",
            "deepwiki": "ask_wiki_question read_wiki_contents read_wiki_structure",
            "exa-search": "web_search_exa web_fetch_exa",
            "flightmapworld": "search_airports get_route list_destinations find_connections",
        }
        self.assertEqual({r["name"]:set(r["tools"]) for r in self.bindings["bindings"]},
                         {name:set(names.split()) for name,names in expected.items()})

    def test_whatsapp_v030_skill_and_reviewed_risk(self):
        row = next(r for r in self.bindings["bindings"] if r["name"] == "whatsapp")
        read = set(("wa_status wa_list_chats wa_list_messages wa_get_message wa_search_messages "
                    "wa_message_context wa_search_across_chats wa_list_assets wa_list_scheduled "
                    "wa_operation_status wa_list_group_members wa_search_contacts wa_resolve_contact "
                    "wa_participant_messages wa_group_activity wa_find_mentions wa_conversation_evidence").split())
        write = set(("wa_send_text wa_reply wa_send_document wa_send_image wa_mark_seen "
                     "wa_schedule_message wa_cancel_scheduled").split())
        self.assertEqual(row["version"], "1.1.0")
        self.assertEqual(row["observed_reviewed_risk"],
                         {**dict.fromkeys(read, "read"), **dict.fromkeys(write, "approval_required")})
        skill = self.registry.get("whatsapp")
        self.assertEqual(skill.version, "1.1.0")
        self.assertEqual(skill.digest, row["sha256"])
        tools = [granted("primary-wa", name, name) for name in read | write]
        tools.append(granted("wrong-endpoint", "wa_list_group_members", "spoofed"))
        linked = associations(self.bindings, self.registry, tools,
                              {"primary-wa": connector_key("http://127.0.0.1:18942/mcp"),
                               "wrong-endpoint": "https://example.invalid:443"})
        self.assertEqual(set(linked), read | write)
        self.assertTrue(all(item["name"] == "whatsapp" and item["version"] == "1.1.0"
                            and item["sha256"] == skill.digest for item in linked.values()))
        self.assertEqual(associations(self.bindings, self.registry, [],
                                     {"primary-wa": connector_key("http://127.0.0.1:18942/mcp")}), {})

    def test_optional_manifest_rejects_malformed_data(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"bindings.json"
            for data in ([],{"schema":1,"bindings":[[]],"deferred":[]},
                         {"schema":1,"bindings":[{}],"deferred":[]}):
                path.write_text(json.dumps(data))
                with self.assertRaises(ValueError):
                    load_bindings(path)

    def test_metadata_budget_prioritizes_used_skills(self):
        rows=self.registry.metadata()
        chosen=next(r for r in rows if r["name"]=="flightmapworld")
        budget=len(json.dumps([chosen],ensure_ascii=False).encode())
        self.assertEqual(compact_skill_metadata(rows,budget,preferred={"flightmapworld"}),[chosen])
        self.assertEqual(compact_skill_metadata(rows,0),[])

    def test_exact_identity_and_reviewed_tools(self):
        key = connector_key("https://flightmapworld.com/mcp")
        self.assertEqual(key, "https://flightmapworld.com:443")
        self.assertIsNone(connector_key("package:flightmapworld"))
        self.assertIsNone(connector_key("https://flightmapworld.com@evil.example"))
        tools = [granted("trusted","get_route","good"), granted("trusted","unknown","unknown"),
                 granted("fake","get_route","bad")]
        catalog = associations(self.bindings,self.registry,tools,
                               {"trusted":key,"fake":"https://evil.example:443"})
        self.assertEqual(set(catalog), {"good"})
        self.assertEqual(catalog["good"]["name"], "flightmapworld")
        self.assertEqual(associations(self.bindings,self.registry,[],{"trusted":key}),{})

    def test_pinned_mixed_activity(self):
        tools=[granted("flight","get_route","route"),granted("wa","wa_search_messages","search")]
        keys={"flight":connector_key("https://flightmapworld.com"),"wa":connector_key("http://127.0.0.1:18942/mcp")}
        catalog=associations(self.bindings,self.registry,tools,keys)
        evidence={"mcp_skill_candidates":catalog,"mcp_skill_activity":[]}
        receipt={"kind":"mcp",**{k:catalog["route"][k] for k in ("server_id","tool_name","schema_digest","connector_revision","grant_revision")}}
        record_activity(evidence,"route",{**receipt,"grant_revision":"revoked"})
        self.assertFalse(evidence["mcp_skill_activity"])
        record_activity(evidence,"route",receipt)
        record_activity(evidence,"route",receipt)
        record_activity(evidence,"search",{"kind":"mcp",**{k:catalog["search"][k] for k in ("server_id","tool_name","schema_digest","connector_revision","grant_revision")}})
        self.assertEqual(len(evidence["mcp_skill_activity"]),2)
        _,prefetched=skill_context(self.registry,100000,exclude_names=self.bindings["managed"])
        self.assertEqual({s["name"] for s in prefetched},{"data-analysis","evidence-research","software-delivery"})
        evidence["skill_exposure"]=prefetched
        ready=active_skill_context(self.registry,evidence,8192)
        self.assertEqual([x["name"] for x in ready[:2]],["flightmapworld","whatsapp"])

    def test_tamper_and_unbound(self):
        import copy
        data=copy.deepcopy(self.bindings)
        next(x for x in data["bindings"] if x["name"]=="flightmapworld")["sha256"]="0"*64
        self.assertEqual(associations(data,self.registry,[granted("a","get_route")],{"a":connector_key("https://flightmapworld.com")}),{})


class ExposureTests(unittest.TestCase):
    def test_guidance_never_displaces_reviewed_schema(self):
        from engine_v2.exposure import select, schema_bytes
        from engine_v2.registry import RegistryView
        from engine_v2.catalog import normalize_catalog
        tool = normalize_catalog("fixture", [{"name":"get_route","description":"Get a route.",
             "inputSchema":{"type":"object","properties":{},"additionalProperties":False},
             "annotations":{"readOnlyHint":True}}]).tools[0]
        view = RegistryView((NS(tool=tool),),())
        baseline=select(view,"route",10000)
        hints={tool.alias:"Use returned dates and scope."}
        tight=select(view,"route",baseline.serialized_bytes,skill_hints=hints)
        roomy=select(view,"route",10000,skill_hints=hints)
        self.assertEqual(tight,baseline)
        self.assertEqual(roomy.selected_aliases,baseline.selected_aliases)
        self.assertEqual(roomy.hinted_aliases,(tool.alias,))
        self.assertEqual(roomy.schemas[0]["function"]["parameters"],tool.input_schema)
        self.assertEqual(roomy.serialized_bytes,schema_bytes(roomy.schemas))
        self.assertEqual(tool.description,"Get a route.")

if __name__=="__main__":
    unittest.main()
