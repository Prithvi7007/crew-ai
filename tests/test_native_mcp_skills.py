import json
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from skill_engine import Registry
from native_mcp_skills import load_bindings, connector_key, associations, record_activity, management_inventory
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
                    "deepwiki":3, "exa-search":2, "flightmapworld":4,
                    "bat-analytics":20, "docling":21, "microsoft-learn":3, "n8n":73}
        self.assertEqual({x["name"]:len(x["tools"]) for x in self.bindings["bindings"]}, expected)
        self.assertEqual(len(self.registry.metadata()), 16)
        for row in self.bindings["bindings"]:
            self.assertEqual(row["sha256"], self.registry.get(row["name"]).digest)
            risk = row.get("observed_reviewed_risk", row.get("observed_catalog_risk"))
            if risk is None:
                self.assertEqual(row["name"], "n8n")
                self.assertIn("requires owner authentication", row["catalog_evidence"])
            else:
                self.assertEqual(set(risk), set(row["tools"]))

    def test_frozen_tool_names(self):
        expected = {
            "developer-box": "runtime_list repository_list repository_open infrastructure_list deployment_target project_list project_create project_open workspace_list workspace_create workspace_status workspace_inspect workspace_select_runtime dependency_fetch execute_command workspace_check publish_changes verify_pull_request_ci merge_pull_request reconcile_merge reconcile_release release_execute release_verify_external release_rollback cycle_report job_status job_cancel workspace_retire_failed_import workspace_finish",
            "presenton": "upload_files start_standard_presentation list_templates upload_template_assets start_template_generation get_job_status",
            "whatsapp": "wa_status wa_list_chats wa_list_messages wa_get_message wa_search_messages wa_message_context wa_search_across_chats wa_send_text wa_reply wa_list_assets wa_send_document wa_send_image wa_mark_seen wa_schedule_message wa_cancel_scheduled wa_list_scheduled wa_operation_status wa_list_group_members wa_search_contacts wa_resolve_contact wa_participant_messages wa_group_activity wa_find_mentions wa_conversation_evidence",
            "deepwiki": "ask_wiki_question read_wiki_contents read_wiki_structure",
            "exa-search": "web_search_exa web_fetch_exa",
            "flightmapworld": "search_airports get_route list_destinations find_connections",
            "bat-analytics": "cancel_job checkpoint_session create_session execute_code execute_sql export_analysis get_artifact get_capabilities get_job_logs get_job_result get_job_status get_session_state inspect_dataset list_artifacts list_datasets list_jobs list_sessions register_dataset request_environment transition_session",
            "docling": "add_list_items_to_list_in_docling_document add_paragraph_to_docling_document add_section_heading_to_docling_document add_table_in_html_format_to_docling_document add_title_to_docling_document check_document_in_local_cache close_list_in_docling_document convert_directory_files_into_docling_document convert_document_into_docling_document create_new_docling_document delete_document_items_at_anchors export_docling_document_to_markdown get_overview_of_document_anchors get_page_thumbnail get_text_of_document_item_at_anchor list_cached_documents open_list_in_docling_document remove_document_from_local_cache save_docling_document search_for_text_in_document_anchors update_text_of_document_item_at_anchor",
            "microsoft-learn": "microsoft_code_sample_search microsoft_docs_fetch microsoft_docs_search",
            "n8n": "add_data_table_column add_data_table_rows archive_agent archive_workflow call_agent create_agent create_data_table create_skill create_workflow_from_code delete_data_table_column delete_skill discover_agent_assets discover_skill_source execute_workflow expand_instance_activity explore_node_resources get_agent get_agent_builder_reference get_agent_session get_data_table_rows get_dependencies get_instance_activity get_instance_context get_node_types get_node_usage get_skill get_user_preferences get_workflow_best_practices get_workflow_details get_workflow_execution get_workflow_history get_workflow_sdk_reference get_workflow_version get_workflow_versions_diff import_skills_from_source install_community_node list_agent_sessions list_agent_versions list_credentials list_n8n_gateway_services list_skill_sources list_workflow_tags mutate_agent open_workflow_form prepare_workflow_pin_data publish_agent publish_workflow rename_data_table rename_data_table_column restore_workflow_version revert_agent save_user_preference search_agents search_data_tables search_n8n_skills search_nodes search_projects search_workflow_executions search_workflows submit_workflow_form test_workflow undo_user_preference unpublish_agent unpublish_workflow update_agent_integration update_credential_description update_skill update_user_preference update_workflow validate_agent validate_node_config validate_workflow verify_agent_mcp_server",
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

    def test_management_inventory_requires_current_review(self):
        endpoint=connector_key("https://flightmapworld.com/mcp")
        def entry(sid,name,status):
            return {"server_id":sid,"tool_name":name,"status":status,"risk":"read","live":True}
        rows=[entry("live","get_route","reviewed"),entry("live","search_airports","unreviewed"),
              entry("live","unexpected_tool","reviewed"),entry("offline","get_route","reviewed"),
              entry("wrong","get_route","reviewed")]
        inventory=management_inventory(self.bindings,self.registry,rows,
            {"live":endpoint,"wrong":"https://evil.example:443"},{"offline":endpoint})
        skills={s["name"]:s for s in inventory}
        self.assertEqual(skills["data-analysis"]["status"],"available")
        self.assertEqual(skills["bat-analytics"]["status"],"not_connected")
        self.assertEqual(skills["google-maps"]["status"],"unbound")
        self.assertIn("package worker",skills["google-maps"]["setup_hint"])
        self.assertEqual(skills["n8n"]["expected_tools"],73)
        self.assertEqual(skills["n8n"]["setup_endpoint"],"https://automation.cadacrew.fun/mcp-server/http")
        self.assertEqual(skills["whatsapp"]["status"],"not_connected")
        flight=skills["flightmapworld"]
        self.assertEqual(flight["status"],"reviewed")
        self.assertEqual(flight["connections"],[
            {"server_id":"live","live":True,"tools":[
                {"name":"get_route","status":"reviewed","risk":"read"},
                {"name":"search_airports","status":"unreviewed","risk":"read"}]},
            {"server_id":"offline","live":False,"tools":[]}])
        lost=management_inventory(self.bindings,self.registry,rows,{},{"offline":endpoint})
        self.assertEqual(next(s for s in lost if s["name"]=="flightmapworld")["status"],"unavailable")
        self.assertFalse(any("token" in s or "endpoint" in s for s in inventory))
        self.assertEqual(associations(self.bindings,self.registry,[],{"n8n":"https://automation.cadacrew.fun:443"}),{})
        linked=associations(self.bindings,self.registry,[granted("n8n","search_workflows","find")],
                            {"n8n":"https://automation.cadacrew.fun:443"})
        self.assertEqual(linked["find"]["name"],"n8n")

    def test_package_connector_key_is_artifact_pinned(self):
        endpoint="package:@cablate/mcp-google-map@1.2.3#"+"a"*64
        self.assertEqual(connector_key(endpoint),endpoint)
        self.assertIsNone(connector_key("package:@cablate/mcp-google-map@1.2.3"))
        self.assertIsNone(connector_key(endpoint+"?secret=1"))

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
