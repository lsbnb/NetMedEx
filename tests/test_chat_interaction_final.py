"""Regression coverage for chat/network state and per-turn language."""
import inspect
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import dash
import networkx as nx
import pytest

from webapp.callbacks import chat_callbacks as module
from webapp.chat_language import chat_label, resolve_reply_language
from webapp.components.chat import create_message_component


class Recorder:
    def __init__(self):
        self.functions = {}
        self.options = {}

    def callback(self, *args, **kwargs):
        def register(function):
            self.functions[function.__name__] = function
            self.options[function.__name__] = (args, kwargs)
            return function
        return register

    def clientside_callback(self, *args, **kwargs):
        pass


@pytest.fixture
def callbacks():
    app = Recorder()
    module.callbacks(app)
    return app


def test_locale_changes_on_each_natural_language_turn():
    client = SimpleNamespace(chat_completion_text=Mock(side_effect=[
        'English', 'Traditional Chinese', 'English', 'Spanish', 'Japanese', 'Korean']))
    previous = 'Traditional Chinese'
    for text, expected in [
        ('Explain MSC.', 'English'), ('請解釋外泌體。', 'Traditional Chinese'),
        ('What evidence supports that?', 'English'),
        ('Explique los exosomas.', 'Spanish'), ('説明してください。', 'Japanese'),
        ('설명해 주세요.', 'Korean')]:
        assert resolve_reply_language(text, previous, client) == expected
        previous = expected
    assert resolve_reply_language('EGFR', 'Traditional Chinese', client) == 'Traditional Chinese'
    assert resolve_reply_language('miR-21', 'Japanese', client) == 'Japanese'
    assert client.chat_completion_text.call_count == 6


def test_classifier_receives_only_the_original_question():
    client = SimpleNamespace(chat_completion_text=Mock(return_value='English'))
    question = 'What does 「外泌體」 mean?'
    assert resolve_reply_language(question, 'Traditional Chinese', client) == 'English'
    assert client.chat_completion_text.call_args.kwargs['messages'][-1]['content'] == question


@pytest.mark.parametrize('language', ['Japanese', 'Korean', 'Spanish', 'French'])
def test_optional_questions_and_path_controls_match_reply_locale(language):
    questions, body = module.parse_suggestions('Evidence.', language=language)
    assert questions
    assert '哪些' not in str(questions)
    component = create_message_component('assistant', 'Evidence.', language=language,
        paths=[{'path': ['A', 'B'], 'names': ['A', 'B'], 'source': 'query_context'}])
    rendered = str(component)
    assert chat_label('focus', language) in rendered
    assert chat_label('query', language) in rendered
    assert '網絡路徑聚焦 / Focus Path' not in rendered
    assert 'not a mechanism claim' not in rendered


def test_unsupported_locale_does_not_inject_english_suggestions():
    assert module.parse_suggestions('Risposta.', language='Italian')[0] == []


def test_scope_indicator_observes_scope_changes(callbacks):
    args, _ = callbacks.options['update_selection_count']
    inputs = args[1]
    assert any(i.component_id == 'chat-scope-state' for i in inputs)
    fn = callbacks.functions['update_selection_count']
    assert 'Reset to Full Network' in str(fn([], [], 'subnetwork', False, None)[4])
    assert 'Full Network' in str(fn([], [], 'full', False, None)[4])
    assert fn([], [], 'full', False, None)[3] is True


def test_clear_resets_both_chats_scope_and_inputs(callbacks, monkeypatch):
    monkeypatch.setattr(module, '_resolve_savepath', lambda value: None)
    result = callbacks.functions['clear_chat'](1, 0, None)
    assert result[3:5] == (False, False)
    assert result[8] == []
    assert len(result[9]) == 1
    assert result[10:] == ('full', '', '', '', '', False)


def test_path_buttons_have_no_competing_server_writer(callbacks):
    assert 'handle_path_focus_btn' not in callbacks.functions


def test_duplicate_turn_is_rejected_without_mutating_history(callbacks, monkeypatch):
    fn = callbacks.functions['send_message']
    session = SimpleNamespace(send_message=Mock())
    lock = threading.Lock()
    lock.acquire()
    monkeypatch.setattr(module, '_sessions', {'fixture': {'session': session, 'turn_lock': lock, 'scope_signature': module.scope_signature({'scope': 'full', 'pmids': []})}})
    monkeypatch.setattr(module, '_resolve_savepath', lambda value: {'graph': 'fixture'})
    monkeypatch.setattr(dash, 'callback_context', SimpleNamespace(triggered=[{'prop_id': 'chat-send-btn.n_clicks'}]))
    values = {name: None for name in inspect.signature(fn).parameters}
    values.update(n1=1, main_input='Explain MSC.', is_disabled=False)
    with pytest.raises(dash.exceptions.PreventUpdate):
        fn(**values)
    session.send_message.assert_not_called()
    lock.release()


def test_invalid_paths_are_not_exposed_as_network_evidence():
    graph = nx.Graph()
    graph.add_edges_from([('A', 'B'), ('B', 'C')])
    response = {'twohop_paths': [{'path': ['A', 'missing', 'C'], 'names': ['A', 'missing', 'C']}]}
    assert module._extract_topology_paths_from_response(graph, response) == []


def test_citation_and_keyword_fallbacks_have_distinct_provenance():
    graph = nx.Graph()
    graph.add_node('A', name='EGFR')
    graph.add_node('B', name='PTEN')
    graph.add_edge('A', 'B', pmids=['12345678'])
    cited = module._extract_topology_paths_from_response(graph, {}, cited_pmids=['12345678'])
    related = module._extract_topology_paths_from_response(graph, {}, search_query='Explain EGFR')
    assert cited[0]['source'] == 'citation_support'
    assert related[0]['source'] == 'query_context'


def test_shared_scope_survives_a_different_worker(tmp_path):
    from webapp.chat_scope import read_chat_scope, write_chat_scope, scope_signature
    graph = str(tmp_path / 'G.pkl')
    initial = scope_signature(read_chat_scope(graph))
    write_chat_scope(graph, ['12345678', '23456789'])
    scoped = read_chat_scope(graph)
    assert scoped == {'scope': 'subnetwork', 'pmids': ['12345678', '23456789']}
    assert scope_signature(scoped) != initial
    assert scope_signature(scoped) == scope_signature({'scope': 'subnetwork', 'pmids': ['23456789', '12345678']})
    write_chat_scope(graph)
    assert scope_signature(read_chat_scope(graph)) == initial


def test_scoped_graph_excludes_unselected_edges_papers_and_quotes():
    from webapp.chat_scope import restrict_graph_to_scope
    graph = nx.Graph()
    graph.graph['pmid_abstract'] = {'1': 'selected', '2': 'outside'}
    graph.add_edge('A', 'B', relations={'1': ['activates'], '2': ['inhibits']},
                   evidences={'1': {'activates': 'selected quote'}, '2': {'inhibits': 'outside quote'}})
    graph.add_edge('B', 'C', relations={'2': ['activates']})
    scoped = restrict_graph_to_scope(graph, {'scope': 'subnetwork', 'pmids': ['1']})
    assert set(scoped.nodes) == {'A', 'B'}
    assert scoped.graph['pmid_abstract'] == {'1': 'selected'}
    assert scoped['A']['B']['relations'] == {'1': ['activates']}
    assert 'outside quote' not in str(scoped['A']['B'])
    assert graph.graph['pmid_abstract'] == {'1': 'selected', '2': 'outside'}


def test_corrupt_scope_is_rejected_instead_of_expanding_to_full(tmp_path):
    from webapp.chat_scope import read_chat_scope
    (tmp_path / 'chat_scope.json').write_text('{"scope":"subnetwork","pmids":[]}')
    with pytest.raises(ValueError):
        read_chat_scope(str(tmp_path / 'G.pkl'))


def test_history_restore_retains_each_turn_language(tmp_path):
    from netmedex.chat import ChatMessage, ChatSession
    session = ChatSession(SimpleNamespace(), SimpleNamespace())
    session.history = [ChatMessage('user', 'Explique los exosomas.', language='Spanish'),
                       ChatMessage('assistant', 'Una respuesta.', language='Spanish')]
    session.full_history = list(session.history)
    history_file = tmp_path / 'history.json'
    session.save_to_file(str(history_file))
    restored = ChatSession(SimpleNamespace(), SimpleNamespace())
    assert restored.load_from_file(str(history_file))
    assert [m.language for m in restored.history] == ['Spanish', 'Spanish']
    assert restored.full_history[-1].language == 'Spanish'
    assert restored.session_language == 'Spanish'


def test_failed_scope_rebuild_does_not_use_stale_full_session(callbacks, monkeypatch, tmp_path):
    from webapp.chat_scope import write_chat_scope
    fn = callbacks.functions['send_message']
    path = tmp_path / 'G.pkl'
    path.touch()
    old_session = SimpleNamespace(send_message=Mock())
    monkeypatch.setattr(module, '_sessions', {str(path): {'session': old_session}})
    monkeypatch.setattr(module, '_resolve_savepath', lambda value: {'graph': str(path)})
    monkeypatch.setattr(module, '_initialize_llm_from_callback_state', Mock(side_effect=RuntimeError('Unavailable')))
    monkeypatch.setattr(dash, 'callback_context', SimpleNamespace(triggered=[{'prop_id': 'chat-send-btn.n_clicks'}]))
    write_chat_scope(str(path), ['30190615'])
    values = {name: None for name in inspect.signature(fn).parameters}
    values.update(n1=1, main_input='Keep my question.', current_messages=[], is_disabled=False)
    result = fn(**values)
    old_session.send_message.assert_not_called()
    assert result[2] == 'Keep my question.'
    assert result[-3:-1] == (False, [])


def test_explicit_reset_is_available_even_with_selected_nodes(callbacks):
    assert callbacks.functions['show_full_network_reset']('subnetwork') == {'display': 'block'}
    assert callbacks.functions['show_full_network_reset']('full') == {'display': 'none'}
    args, _ = callbacks.options['initialize_chat']
    assert any(item.component_id == 'chat-reset-scope-btn' for item in args[1])


def test_scope_manifest_published_by_background_process(tmp_path):
    import subprocess
    import sys
    from webapp.chat_scope import read_chat_scope
    graph = str(tmp_path / 'G.pkl')
    subprocess.run([sys.executable, '-c',
        'import sys; from webapp.chat_scope import write_chat_scope; write_chat_scope(sys.argv[1], ["30190615"])',
        graph], check=True, timeout=20)
    assert read_chat_scope(graph) == {'scope': 'subnetwork', 'pmids': ['30190615']}


def test_scoped_node_and_edge_inventories_do_not_leak_pmids():
    from webapp.chat_scope import restrict_graph_to_scope
    graph = nx.Graph()
    graph.add_node('A', pmids={'1', '2'})
    graph.add_node('B', pmids=['1', '2'])
    graph.add_edge('A', 'B', pmids=['1', '2'], relations={'1': ['activates'], '2': ['inhibits']})
    scoped = restrict_graph_to_scope(graph, {'scope': 'subnetwork', 'pmids': ['1']})
    assert scoped.nodes['A']['pmids'] == ['1']
    assert scoped['A']['B']['pmids'] == ['1']
    assert graph.nodes['A']['pmids'] == {'1', '2'}


def test_cross_worker_turn_lock_rejects_overlapping_requests(tmp_path):
    from webapp.chat_scope import ChatTurnLock
    first, second = ChatTurnLock(str(tmp_path / 'G.pkl')), ChatTurnLock(str(tmp_path / 'G.pkl'))
    assert first.acquire()
    assert second.acquire() is False
    first.release()
    assert second.acquire()
    second.release()


def test_clear_changes_scope_revision_even_when_already_full(tmp_path):
    from webapp.chat_scope import read_chat_scope, write_chat_scope, scope_signature
    path = str(tmp_path / 'G.pkl')
    before = scope_signature(read_chat_scope(path))
    write_chat_scope(path, reset_history=True)
    assert scope_signature(read_chat_scope(path)) != before


def test_scope_action_is_disabled_during_generation(callbacks):
    result = callbacks.functions['update_selection_count']([], [], 'subnetwork', True, None)
    assert result[3] is True


def test_reset_ignores_still_selected_nodes_and_restores_all_documents(callbacks, monkeypatch, tmp_path):
    from webapp.chat_scope import read_chat_scope
    import netmedex.graph
    import netmedex.rag
    import netmedex.graph_rag
    path = tmp_path / 'G.pkl'
    path.touch()
    graph = nx.Graph()
    graph.graph['pmid_abstract'] = {'30190615': 'selected', '34912294': 'other paper'}
    fake_rag = SimpleNamespace(index_abstracts=Mock())
    client = SimpleNamespace(client=True, anthropic_client=None)
    monkeypatch.setattr(module, '_sessions', {})
    monkeypatch.setattr(module, '_resolve_savepath', lambda value: {'graph': str(path)})
    monkeypatch.setattr(module, '_initialize_llm_from_callback_state', lambda **kwargs: client)
    monkeypatch.setattr(module, '_resolve_chat_llm_client', lambda value, **kwargs: value)
    monkeypatch.setattr(netmedex.graph, 'load_graph', lambda path: graph)
    monkeypatch.setattr(netmedex.rag, 'AbstractRAG', lambda client: fake_rag)
    monkeypatch.setattr(netmedex.graph_rag, 'GraphRetriever', lambda graph, **kwargs: SimpleNamespace())
    monkeypatch.setattr(dash, 'callback_context', SimpleNamespace(triggered_id='chat-reset-scope-btn'))
    fn = callbacks.functions['initialize_chat']
    values = {name: None for name in inspect.signature(fn).parameters}
    values.update(set_progress=Mock(), n_clicks=1, reset_clicks=1,
                  selected_nodes=[{'id': 'A', 'pmids': ['30190615']}],
                  selected_edges=[], scope_state='subnetwork', session_language='English')
    result = fn(**values)
    assert result[-1] == 'full'
    assert {doc.pmid for doc in fake_rag.index_abstracts.call_args.args[0]} == {'30190615', '34912294'}
    assert read_chat_scope(str(path))['scope'] == 'full'
