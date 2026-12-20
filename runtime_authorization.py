"""Re-read project and plugin grants at a trusted dispatch boundary."""
import plugin_registry
import mcp_registry
import mcp_write
import runtime_adapter_policy
import runtime_permissions
import workspace_store


def current_decision(connection, *, name, project_id, plan, offered_names, declaration):
    if declaration is None:
        return runtime_permissions.PermissionDecision(False,'no_declaration')
    grants=workspace_store.project(connection,project_id)['settings']['plugins']
    live=[]
    if declaration.adapter=='mcp_proposal':
        live=mcp_write.proposal_snapshot(workspace_store.project(connection,project_id)['id'])
        grants=[*grants,*(p['key'] for p in live)]
        return runtime_permissions.decide(name,offered_names=offered_names,
            frozen_grants=plan['enabled'],live_grants=grants,declaration=declaration,
            frozen_plugins=plan.get('write_proposals',[]),live_plugins=live,
            frozen_scope=plan.get('write_scope',()))
    if declaration.grant not in runtime_adapter_policy.BUILTIN_ADAPTERS and declaration.grant in grants:
        try:
            live=(mcp_registry.snapshot([declaration.grant],project_id=workspace_store.project(connection,project_id)['id']) if declaration.adapter=='mcp_read'
                  else plugin_registry.resolve(connection,[declaration.grant]))
        except ValueError:
            return runtime_permissions.PermissionDecision(False,'live_plugin_unavailable')
    return runtime_permissions.decide(name,offered_names=offered_names,
        frozen_grants=plan['enabled'],live_grants=grants,declaration=declaration,
        frozen_plugins=plan['plugins']+plan.get('mcp_tools',[]),live_plugins=live,
        frozen_scope=plan.get(declaration.frozen_scope,()) if declaration.frozen_scope else ())
