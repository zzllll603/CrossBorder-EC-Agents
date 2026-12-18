"""Resume linked inspection proposals from the committed MySQL decision."""

from functools import lru_cache
import json
from typing import TypedDict

from langgraph.checkpoint.mongodb import MongoDBSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pymongo import MongoClient
from pymongo.errors import PyMongoError

from .service import db, digest, require


class ApprovalState(TypedDict, total=False):
    action_id: str
    payload_hash: str
    decision: str


def wait_for_decision(state: ApprovalState):
    decision = interrupt(dict(action_id=state["action_id"], payload_hash=state["payload_hash"]))
    return {"decision": decision}


@lru_cache(maxsize=1)
def graph():
    from ...api_view.web_config import MONGODB_DB_NAME, MONGODB_URI

    client = MongoClient(MONGODB_URI, serverSelectionTimeoutMS=2500)
    try:
        saver = MongoDBSaver(
            client,
            db_name=MONGODB_DB_NAME,
            checkpoint_collection_name="ops_approval_checkpoints",
            writes_collection_name="ops_approval_writes",
            ttl=90 * 86400,
        )
    except Exception:
        client.close()
        raise
    builder = StateGraph(ApprovalState)
    builder.add_node("approval", wait_for_decision)
    builder.add_edge(START, "approval")
    builder.add_edge("approval", END)
    return builder.compile(checkpointer=saver)


def close():
    if graph.cache_info().currsize:
        graph().checkpointer.client.close()
        graph.cache_clear()


def notify(c, tenant, action):
    c.execute(
        "INSERT INTO outbox_event(tenant_id,aggregate_id,event_type,payload_json,publish_state,available_at) "
        "VALUES(%s,%s,'APPROVAL_GRAPH',JSON_OBJECT(),'PENDING',UTC_TIMESTAMP(6))",
        (tenant, action),
    )


def resume(row):
    resource = graph()
    config = {"configurable": {"thread_id": "ops:" + row["id"]}}
    state = resource.get_state(config)
    if not state.values:
        resource.invoke({"action_id": row["id"], "payload_hash": row["payload_hash"]}, config)
        state = resource.get_state(config)
    if state.next and not any(task.interrupts for task in state.tasks):
        resource.invoke(None, config)
        state = resource.get_state(config)
    require(
        state.values["payload_hash"] == row["payload_hash"] == digest(json.loads(row["payload"])),
        "检查点与动作摘要不匹配",
        409,
    )
    if row["decision"] == "PENDING":
        return
    if state.next:
        resource.invoke(Command(resume=row["decision"]), config)
    require(
        resource.get_state(config).values.get("decision") == row["decision"], "审批检查点状态不一致", 409
    )


def dispatch(tenant=None):
    from .service import Problem

    with db().transaction() as c:
        c.execute(
            "SELECT id,tenant_id,aggregate_id FROM outbox_event WHERE event_type='APPROVAL_GRAPH' "
            "AND publish_state='PENDING' AND available_at<=UTC_TIMESTAMP(6) "
            "AND (%s IS NULL OR tenant_id=%s) ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED",
            (tenant, tenant),
        )
        entry = c.fetchone()
        if not entry:
            return False
        c.execute(
            "SELECT id,payload,payload_hash,decision,state FROM ops_action WHERE tenant=%s AND id=%s FOR UPDATE",
            (entry["tenant_id"], entry["aggregate_id"]),
        )
        row = c.fetchone()
        if row:
            try:
                resume(row)
            except PyMongoError:
                c.execute(
                    "UPDATE outbox_event SET available_at=DATE_ADD(UTC_TIMESTAMP(),INTERVAL 30 SECOND) "
                    "WHERE id=%s",
                    (entry["id"],),
                )
                return True
            except Problem as exc:
                c.execute(
                    "UPDATE ops_action SET state='STALE',reason=%s WHERE id=%s", (str(exc), row["id"])
                )
            else:
                if row["state"] == "WAITING_GRAPH" and row["decision"] == "APPROVED":
                    c.execute("UPDATE ops_action SET state='QUEUED' WHERE id=%s", (row["id"],))
        c.execute("UPDATE outbox_event SET publish_state='DELIVERED' WHERE id=%s", (entry["id"],))
        return True
