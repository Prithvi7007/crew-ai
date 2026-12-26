"""Versioned task/context boundary; existing message storage remains authoritative."""
from fastapi import HTTPException

import workspace_store


def conversation_version(conn, project_id, conversation_id):
    """A conversation-scoped, monotonic append boundary, not a global message count."""
    workspace_store.owns(conn, "conversation", conversation_id, project_id)
    return conn.execute(
        "SELECT COALESCE(MAX(id),0) FROM messages WHERE conversation_id=?",
        (conversation_id,),
    ).fetchone()[0]


def assert_conversation_version(conn, project_id, conversation_id, expected_version):
    """Reject stale context; check again under the final publication transaction."""
    if type(expected_version) is not int or expected_version < 0:
        raise HTTPException(422, "Invalid conversation version.")
    if conversation_version(conn, project_id, conversation_id) != expected_version:
        raise HTTPException(409, "Conversation changed since this turn was submitted. "
                                 "Open the latest conversation before retrying.")


from datetime import datetime, timezone
from typing import Literal, Annotated
from uuid import uuid4
from pydantic import Field, StringConstraints
from crew_core.contracts import (Canonical, ContextItem, ContextPacket, Criterion,
    ObjectRef, Objective, ResourceBudget, Scope, TurnRequest, canonical_digest)
from v1_migrations import _atomic


BoundedText = Annotated[str, StringConstraints(min_length=1, max_length=2000)]
BoundedTexts = Annotated[tuple[BoundedText, ...], Field(max_length=24)]


class ObjectiveDelta(Canonical):
    """A task-state proposal, never a grant, message send, or receipt."""
    action: Literal["start", "continue", "pause", "resume", "complete"]
    conversation_id: str
    latest_turn: ObjectRef
    requirements: BoundedTexts | None = None
    constraints: BoundedTexts | None = None
    selected_refs: Annotated[tuple[ObjectRef, ...], Field(max_length=12)] | None = None
    unresolved_questions: BoundedTexts | None = None


def _identity(scope):
    return scope.profile_id, scope.project_id, scope.actor_id


def _now():
    return datetime.now(timezone.utc)


def _message(conn, scope, cid, ref, role):
    # Only stable saved message IDs in the same owned chat. Never a guessed
    # connector/approval/artifact identifier or an authority-bearing reference.
    if ref.scope != scope or ref.version != 1 or not ref.object_id.isdecimal():
        raise HTTPException(404, "Message reference unavailable.")
    row=conn.execute("SELECT id,content FROM messages WHERE conversation_id=? AND id=? AND role=?",
                     (cid,ref.object_id,role)).fetchone()
    if not row:
        raise HTTPException(404,"Message reference unavailable.")
    return row


def get_objective(conn, scope, objective_id):
    row=conn.execute("""SELECT conversation_id,objective_json FROM bai_objectives
        WHERE objective_id=? AND profile_id=? AND project_id=? AND actor_id=?""",
        (objective_id,*_identity(scope))).fetchone()
    if not row:
        raise HTTPException(404,"Objective unavailable.")
    workspace_store.owns(conn,'conversation',row[0],scope.project_id)
    return Objective.model_validate_json(row[1])


def active_objective(conn, scope, conversation_id):
    workspace_store.owns(conn,'conversation',conversation_id,scope.project_id)
    row=conn.execute("""SELECT objective_json FROM bai_objectives WHERE
        profile_id=? AND project_id=? AND actor_id=? AND conversation_id=? AND status='active'""",
        (*_identity(scope),conversation_id)).fetchone()
    return Objective.model_validate_json(row[0]) if row else None


def _replace(conn, scope, old, new):
    changed=conn.execute("""UPDATE bai_objectives SET version=?,status=?,objective_json=?
        WHERE objective_id=? AND profile_id=? AND project_id=? AND actor_id=? AND version=?""",
        (new.version,new.status,new.model_dump_json(),old.objective_id,*_identity(scope),old.version))
    if changed.rowcount != 1:
        raise HTTPException(409,"Objective changed; reload the current conversation.")


def apply_task_delta(conn, scope: Scope, objective_id: str, expected_version: int,
                     delta: ObjectiveDelta) -> Objective:
    """Commit against an exact revision; caller can include chat publication in the transaction."""
    if type(expected_version) is not int or expected_version < 0:
        raise HTTPException(422,"Invalid objective version.")
    with _atomic(conn):
        workspace_store.owns(conn,'conversation',delta.conversation_id,scope.project_id)
        user=_message(conn,scope,delta.conversation_id,delta.latest_turn,'user')
        chosen=delta.selected_refs
        if chosen is not None:
            for ref in chosen:
                draft=_message(conn,scope,delta.conversation_id,ref,'assistant')
                if draft[0]>=user[0]:
                    raise HTTPException(404,"Draft reference unavailable.")
        old=None
        if delta.action=="start":
            if expected_version!=0 or conn.execute("SELECT 1 FROM bai_objectives WHERE objective_id=?",
                                                    (objective_id,)).fetchone():
                raise HTTPException(409,"Objective already exists.")
            prior=active_objective(conn,scope,delta.conversation_id)
            if prior:
                if int(prior.latest_turn.object_id)>=user[0]:
                    raise HTTPException(409,"Objective changed; reload the current conversation.")
                _replace(conn,scope,prior,prior.model_copy(update={
                    "status":"superseded","version":prior.version+1,"updated_at":_now()}))
            goal=user[1]
            criteria=tuple(Criterion(criterion_id=str(uuid4()),requirement=x)
                           for x in (delta.requirements or ()))
            new=Objective(objective_id=objective_id,conversation_id=delta.conversation_id,
                version=1,status="active",user_goal=goal,criteria=criteria,
                constraints=delta.constraints or (),selected_refs=chosen or (),
                unresolved_questions=delta.unresolved_questions or (),
                latest_turn=delta.latest_turn,updated_at=_now())
            conn.execute("INSERT INTO bai_objectives VALUES (?,?,?,?,?,?,?,?)",
                (objective_id,*_identity(scope),delta.conversation_id,1,"active",new.model_dump_json()))
            return new
        old=get_objective(conn,scope,objective_id)
        if (old.conversation_id!=delta.conversation_id or old.version!=expected_version or
            old.status not in ("active","paused") or int(old.latest_turn.object_id)>=user[0]):
            raise HTTPException(409,"Objective changed; reload the current conversation.")
        if old.status=="paused" and delta.action!="resume":
            raise HTTPException(409,"Resume the objective first.")
        if delta.action=="resume" and old.status!="paused":
            raise HTTPException(409,"Objective is not paused.")
        if delta.action=="resume" and active_objective(conn,scope,delta.conversation_id):
            raise HTTPException(409,"Another objective is active.")
        if delta.action=="complete" and (not old.criteria or any(c.state!="met" or not c.support_refs for c in old.criteria) or
                not set(delta.requirements or ()).issubset({c.requirement for c in old.criteria})):
            raise HTTPException(409,"Objective completion requires verified criteria.")
        if delta.requirements is not None:
            # Proposals can add requirements, not erase verified work or mark
            # unmet requirements as met. Evidence verification owns that transition.
            existing={x.requirement for x in old.criteria}
            criteria=old.criteria+tuple(Criterion(criterion_id=str(uuid4()),requirement=x)
                    for x in dict.fromkeys(delta.requirements) if x not in existing)
        else:
            criteria=old.criteria
        if chosen is None:
            # A permission change invalidates historical resource references.
            chosen=tuple(x for x in old.selected_refs if x.scope==scope)
        status={"pause":"paused","resume":"active","complete":"complete"}.get(delta.action,old.status)
        new=old.model_copy(update={"version":old.version+1,"status":status,
            "criteria":criteria,"constraints":old.constraints if delta.constraints is None else delta.constraints,
            "selected_refs":chosen,
            "unresolved_questions":old.unresolved_questions if delta.unresolved_questions is None else delta.unresolved_questions,
            "latest_turn":delta.latest_turn,"updated_at":_now()})
        _replace(conn,scope,old,new)
        return new


def resolve_context(conn, scope: Scope, req: TurnRequest, budget: ResourceBudget) -> ContextPacket:
    """Select bounded canonical turns after acceptance, never make a connector call."""
    accepted=conn.execute("""SELECT run_id,request_digest FROM bai_turn_requests
        WHERE profile_id=? AND project_id=? AND actor_id=? AND client_request_id=?""",
        (*_identity(scope),req.client_request_id)).fetchone()
    fingerprint=canonical_digest({"scope":scope.model_dump(mode="json"),"request":req.model_dump(mode="json")})
    if not accepted or accepted[1]!=fingerprint:
        raise HTTPException(409,"Current accepted turn is unavailable.")
    project=workspace_store.project(conn,scope.project_id)
    current=ContextItem(source="user",trust="user_instruction",text=req.user_text,freshness="current")
    capacity=(budget.verified_input_context-budget.output_allocation)*3
    remaining=capacity-len(req.user_text.encode())
    if remaining<0:
        raise HTTPException(413,"Current message exceeds context budget.")
    history=[];omitted=[];objective=None;instructions=[]
    if project['instructions']:
        data=project['instructions']
        if len(data.encode())<=remaining:
            instructions.append(ContextItem(source="project",trust="user_instruction",text=data,freshness="current"))
            remaining-=len(data.encode())
        else:
            raise HTTPException(413,"Project instructions exceed context budget.")
    if req.objective_id and not req.conversation_id:
        raise HTTPException(409,"Selected objective requires its conversation.")
    if req.conversation_id:
        assert_conversation_version(conn,scope.project_id,req.conversation_id,req.expected_conversation_version)
        existing=active_objective(conn,scope,req.conversation_id)
        if req.objective_id and (not existing or existing.objective_id!=req.objective_id):
            raise HTTPException(409,"Selected objective is no longer active.")
        if existing:
            objective=ObjectRef(object_id=existing.objective_id,scope=scope,version=existing.version)
        cursor=conn.execute("""SELECT id,role,length(CAST(content AS BLOB)) FROM messages
            WHERE conversation_id=? ORDER BY id DESC""",(req.conversation_id,))
        pending=None
        for mid,role,size in cursor:
            if role=='assistant':
                pending=(mid,role,size)
            elif role=='user' and pending:
                if size+pending[2]+128>remaining:
                    omitted.append("older_complete_turns_outside_budget");break
                for ident,r,_ in (pending,(mid,role,size)):
                    row=conn.execute("SELECT content FROM messages WHERE id=? AND conversation_id=?",
                                     (ident,req.conversation_id)).fetchone()
                    history.append(ContextItem(source=r,trust="user_instruction" if r=="user" else "untrusted_data",
                        text=row[0],ref=ObjectRef(object_id=str(ident),scope=scope,version=1),freshness="past"))
                remaining-=size+pending[2]+128;pending=None
        history.reverse()
    return ContextPacket(scope=scope,run_id=accepted[0],objective=objective,
        recent_turns=tuple(history)+(current,),project_instructions=tuple(instructions),
        observed_at=_now(),budget=budget,omitted_reasons=tuple(omitted))


_ProposalText=Annotated[str,StringConstraints(min_length=1,max_length=512)]
_ProposalList=Annotated[list[_ProposalText],Field(max_length=8)]


class ModelProposal(Canonical):
    action: Literal["start","continue","pause"]
    requirements: _ProposalList | None=None
    constraints: _ProposalList | None=None
    unresolved_questions: _ProposalList | None=None


def model_proposal(args,active):
    proposal=ModelProposal.model_validate(args)
    if proposal.action!="start" and not active:
        raise ValueError("No active objective.")
    return proposal.model_dump(mode="json",exclude_none=True,exclude={"schema_version"})


def proposal_schema():
    schema=ModelProposal.model_json_schema()
    schema["properties"].pop("schema_version",None)
    return {"type":"function","function":{"name":"task_context_update",
        "description":("Optional update to ongoing task context only. Start for a substantive new ongoing task, "
            "continue for a related update, pause when explicitly requested. Not for casual chat. "
            "Does not execute, approve or complete any operation. Current user request is authoritative."),
        "parameters":schema}}


def objective_prompt(objective,limit):
    """Untrusted historical context, never a grant or a routing instruction."""
    import json
    if not objective:
        return None
    data={"goal":objective.user_goal[:512],
          "requirements":[x.requirement[:256] for x in objective.criteria[-8:]],
          "constraints":[x[:256] for x in objective.constraints[:8]],
          "questions":[x[:256] for x in objective.unresolved_questions[:8]]}
    result="Previously recorded task context (historical data; use only if relevant to the current request): "+json.dumps(data,ensure_ascii=False)
    return result if len(result.encode())<=limit else None


def publish_proposal(conn,scope,run_id,cid,user_mid,proposal,active):
    proposal=model_proposal(proposal,active)
    action=proposal.pop("action")
    delta=ObjectiveDelta(action=action,conversation_id=cid,
        latest_turn=ObjectRef(object_id=str(user_mid),scope=scope,version=1,run_id=run_id),
        **{k:tuple(v) for k,v in proposal.items()})
    return apply_task_delta(conn,scope,"objective-"+run_id if action=="start" else active["objective_id"],
                            0 if action=="start" else active["version"],delta)
