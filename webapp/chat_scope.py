"""Small atomic scope manifest shared by Dash foreground/background workers."""
from __future__ import annotations

from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import tempfile
import sqlite3
import uuid


@contextmanager
def history_transaction(graph_path):
    """Serialize only history publication and clear, never hold this during inference."""
    path = Path(graph_path).with_name("chat_commit.sqlite")
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        yield


def read_chat_scope(graph_path: str) -> dict:
    path = Path(graph_path).parent / 'chat_scope.json'
    if not path.exists():
        return {'scope': 'full', 'pmids': []}
    scope = json.loads(path.read_text(encoding='utf-8'))
    if (not isinstance(scope, dict) or scope.get('scope') not in ('full', 'subnetwork')
            or not isinstance(scope.get('pmids'), list)
            or any(not isinstance(p, str) for p in scope['pmids'])
            or (scope['scope'] == 'subnetwork' and not scope['pmids'])):
        raise ValueError('Invalid saved chat scope; select the network scope again')
    return scope


def scope_signature(scope: dict) -> str:
    # Ordering of selection is immaterial to retrieval scope.
    payload = {'scope': scope['scope'], 'pmids': sorted(set(scope.get('pmids', []))),
               'revision': scope.get('revision', '')}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def write_chat_scope(graph_path: str, pmids=None, *, reset_history: bool = False) -> dict:
    scope = {'scope': 'full' if pmids is None else 'subnetwork',
             'pmids': sorted({str(p) for p in (pmids or []) if p})}
    if pmids is not None and not scope['pmids']:
        raise ValueError('A selected sub-network must contain literature evidence')
    if reset_history:
        scope['revision'] = uuid.uuid4().hex
    directory = Path(graph_path).parent
    directory.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=directory,
                                         prefix='.chat-scope-', delete=False) as stream:
            temp_path = Path(stream.name)
            json.dump(scope, stream)
        os.replace(temp_path, directory / 'chat_scope.json')
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
    return scope


def restrict_graph_to_scope(graph, scope):
    if scope['scope'] == 'full':
        return graph
    from netmedex.chat import ChatSession
    pmids = set(scope['pmids'])
    restricted = ChatSession._build_pmid_restricted_subgraph(graph, pmids)
    for node, attrs in graph.nodes(data=True):
        values = attrs.get("pmids") or []
        if isinstance(values, str):
            values = [values]
        if graph.degree(node) == 0 and pmids.intersection(map(str, values)):
            restricted.add_node(node, **attrs)
    # Node inventories and UI topology fallbacks also consult flat PMID lists.
    for data in [d for _, d in restricted.nodes(data=True)] + [d for _, _, d in restricted.edges(data=True)]:
        if 'pmids' in data:
            values = data['pmids']
            values = [values] if isinstance(values, str) else (values or [])
            data['pmids'] = [p for p in values if str(p) in pmids]
    for key in ('pmid_abstract', 'pmid_title', 'pmid_metadata'):
        restricted.graph[key] = {p: v for p, v in (graph.graph.get(key) or {}).items()
                                 if str(p) in pmids}
    return restricted


class ChatTurnLock:
    """Nonblocking cross-worker lock; SQLite releases it if a worker exits."""
    def __init__(self, graph_path: str):
        self.path = Path(graph_path).parent / 'chat_turn.sqlite'
        self.connection = None

    def acquire(self) -> bool:
        connection = sqlite3.connect(self.path, timeout=0)
        try:
            connection.execute('BEGIN IMMEDIATE')
        except sqlite3.OperationalError as error:
            connection.close()
            if 'locked' in str(error).lower():
                return False
            raise
        self.connection = connection
        return True

    def release(self):
        if self.connection is not None:
            self.connection.rollback()
            self.connection.close()
            self.connection = None
