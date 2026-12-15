"""Тесты возобновления вопроса после сбоя ClaudeHub — вырезаны из tests/test_research_page.py 2026-12-15.
Для чтения: импорты и фикстуры — в исходном файле на коммите до архивации."""

@pytest.mark.parametrize('followup,should_resume', [('Продолжи', True), ('Другой вопрос', False)])
def test_web_gateway_interruption_keeps_confirmed_results(bot, monkeypatch, followup, should_resume):
    from kultura_bot.engine import agent, gateway

    bot.svc.config['claudehub_key'] = 'test-hub'
    monkeypatch.setattr(bot_settings, 'DIALOG_MAX_CHARS', 100)
    observed = []

    def model_turn(client, *, history, user_content, **kwargs):
        observed.append(history)
        messages = [*history, {'role': 'user', 'content': user_content}]
        if len(observed) == 1:
            messages.extend([
                {'role': 'assistant', 'content': [use('analytics_dashboard', {}, 'receipt-1')]},
                {'role': 'user', 'content': [tools.tool_result('receipt-1', 'confirmed value 47')]},
            ])
            raise agent.InterruptedGatewayTurn(gateway.TemporaryGatewayError('HTTP 502'), messages)
        return agent.TurnResult(text='Готово', messages=messages)

    monkeypatch.setattr(agent, 'run_turn', model_turn)
    site = bot.env.site
    site.web_queue.append(web_job(model='claude-opus-5-5'))
    assert bot.svc.take_web_job()
    failed = site.web_finished[-1][1]
    assert failed['status'] == 'error' and 'Продолжи' in failed['shown']
    assert 'confirmed value 47' in str(bot.env.store.get_dialog('web:' + TID)['messages'])

    site.web_queue.append(web_job(qid='q' + 'C' * 16, model='claude-opus-5-5', question=followup))
    assert bot.svc.take_web_job()
    assert site.web_finished[-1][1]['status'] == 'done'
    assert ('confirmed value 47' in str(observed[-1])) is should_resume


def test_gateway_resume_keeps_one_question_and_rejects_late_first_result(site_db):
    from kultura_bot import web
    now = int(time.time())
    question = web.ask(ADMIN, 'Составь отчёт', mode='report', now=now)
    qid = question['id']
    assert web.claim(now)['id'] == qid
    digest = '5' * 64
    failure = {'status': 'error', 'error': 'server: HTTP 502', 'retry_checkpoint': digest,
               'cost_usd': .04, 'steps': 2, 'fast_steps': 0}
    assert web.finish(qid, failure, now)['status'] == 'queued'
    assert web.finish(qid, failure, now) == {'ok': False, 'status': 'queued'}
    following = web.ask(ANNA, 'Что дальше?', thread_id=question['thread_id'], now=now)
    assert web.claim(now + 59, shared=True, recovery=True) is None
    assert web.claim(now + 61, shared=True) is None
    claimed = web.claim(now + 61, shared=True, recovery=True)
    assert claimed['id'] == qid and claimed['recovery'] == {
        'checkpoint': digest, 'cost_usd': .04, 'steps': 2, 'fast_steps': 0}
    assert web.finish(qid, failure, now + 62) == {'ok': False, 'status': 'taken'}
    assert web.finish(qid, dict(failure, recovery_attempt=digest), now + 63)['status'] == 'error'
    assert web.claim(now + 64, shared=True, recovery=True)['id'] == following['id']
    assert len(web.thread(ADMIN, question['thread_id'])['questions']) == 2


@pytest.mark.parametrize('newer', [False, True])
def test_operator_can_resume_only_the_latest_confirmed_failure_once(site_db, newer):
    from kultura_bot import web
    now = int(time.time())
    q = web.ask(ADMIN, 'Проверь отчёт', mode='report', now=now)
    web.claim(now)
    web.finish(q['id'], {'status': 'error', 'error': 'server: ClaudeHub отклонил запрос: HTTP 502',
                         'steps': 2, 'cost_usd': .03, 'shown': 'Выполненные шаги сохранены.'}, now)
    digest = '6' * 64
    assert not web.resume_failed_gateway_question(q['id'], digest, finished_ts=now - 1)
    if newer:
        web.ask(ADMIN, 'Следующий вопрос', thread_id=q['thread_id'], now=now)
        assert not web.resume_failed_gateway_question(q['id'], digest, finished_ts=now)
        return
    assert web.resume_failed_gateway_question(q['id'], digest, finished_ts=now)
    assert not web.resume_failed_gateway_question(q['id'], digest, finished_ts=now)
    assert web.claim(now + 2, recovery=True)['recovery']['steps'] == 2


def test_worker_resumes_only_matching_checkpoint_with_original_budget(bot, monkeypatch):
    from kultura_bot.engine import agent, gateway
    bot.svc.config['claudehub_key'] = 'test-hub'
    site = bot.env.site
    seen = []

    def model_turn(client, *, history, user_content, ctx, **kwargs):
        seen.append(history)
        if len(seen) == 1:
            ctx.spend.usd, ctx.spend.steps = .04, 2
            saved = [{'role': 'user', 'content': user_content},
                     {'role': 'assistant', 'content': [use('analytics_dashboard', {}, 'receipt-1')]},
                     {'role': 'user', 'content': [tools.tool_result('receipt-1', 'confirmed value 47')]}]
            raise agent.InterruptedGatewayTurn(gateway.TemporaryGatewayError('HTTP 502'), saved)
        assert ctx.spend.usd == .04 and ctx.spend.steps == 2
        assert 'confirmed value 47' in str(history) and 'Продолжи тот же вопрос' in str(user_content)
        ctx.spend.usd += .02
        ctx.spend.steps += 1
        return agent.TurnResult(text='Готово', messages=history)

    monkeypatch.setattr(agent, 'run_turn', model_turn)
    site.web_queue.append(web_job(model='claude-opus-5-5'))
    assert bot.svc.take_web_job()
    first = site.web_finished[-1][1]
    recovery = dict(checkpoint=first['retry_checkpoint'], cost_usd=.04, steps=2, fast_steps=0)
    site.web_queue.append(web_job(model='claude-opus-5-5', recovery=dict(recovery, checkpoint='0' * 64)))
    assert bot.svc.take_web_job()
    assert len(seen) == 1 and site.web_finished[-1][1]['cost_usd'] == .04
    site.web_queue.append(web_job(model='claude-opus-5-5', recovery=recovery))
    assert bot.svc.take_web_job()
    final = site.web_finished[-1][1]
    assert len(seen) == 2 and final['status'] == 'done' and final['steps'] == 3 and final['cost_usd'] == .06
    assert final['recovery_attempt'] == recovery['checkpoint']


def test_old_ack_cannot_drop_saved_response_from_resumed_question(tmp_path):
    from kultura_bot.engine.store import Store
    store = Store(str(tmp_path / 'worker.db'))
    try:
        old = {'status': 'error', 'retry_checkpoint': '1' * 64}
        new = {'status': 'done', 'recovery_attempt': '1' * 64}
        store.save_research_result(QID, old)
        store.save_research_result(QID, new)
        store.drop_research_result(QID, old)
        store.save_research_result(QID, old)
        assert store.pending_research_results(time.time() + 1) == [(QID, new)]
        written = dict(new, write_report=True, recovery_attempt='2' * 64)
        store.save_research_result(QID, written)
        store.drop_research_result(QID, new)
        store.save_research_result(QID, new)
        assert store.pending_research_results(time.time() + 1) == [(QID, written)]
    finally:
        store.close()


def test_partial_stream_saves_previous_results_without_queueing_replay(bot, monkeypatch):
    from kultura_bot.engine import agent, gateway
    bot.svc.config['claudehub_key'] = 'test-hub'

    def incomplete(client, *, user_content, **kwargs):
        steps = [{'role': 'user', 'content': user_content},
                 {'role': 'assistant', 'content': [use('analytics_dashboard', {}, 'receipt')]},
                 {'role': 'user', 'content': [tools.tool_result('receipt', 'value 47')]}]
        raise agent.InterruptedGatewayTurn(gateway.IncompleteGatewayStream('partial'), steps)

    monkeypatch.setattr(agent, 'run_turn', incomplete)
    bot.env.site.web_queue.append(web_job(model='claude-opus-5-5'))
    assert bot.svc.take_web_job()
    result = bot.env.site.web_finished[-1][1]
    assert result['status'] == 'error' and 'retry_checkpoint' not in result
    assert 'value 47' in str(bot.env.store.get_dialog('web:' + TID)['messages'])


def test_report_writing_is_claimed_once_and_fences_prior_attempts(site_db):
    from kultura_bot import web
    now = int(time.time())
    qid = web.ask(ADMIN, 'Итоги месяца', mode='report', now=now)['id']
    web.claim(now)
    first = {'status': 'error', 'retry_checkpoint': '1' * 64, 'steps': 2, 'cost_usd': .04}
    assert web.finish(qid, first, now)['status'] == 'queued'
    assert web.claim(now + 61, recovery=True)['id'] == qid
    failure = {'status': 'error', 'recovery_attempt': '1' * 64, 'report_checkpoint': '2' * 64,
               'steps': 8, 'cost_usd': .29}
    assert web.finish(qid, failure, now + 62)['status'] == 'queued'
    assert web.claim(now + 63, recovery=True) is None
    writing = web.claim(now + 64, recovery=True, write_report=True)
    assert writing['id'] == qid and writing['recovery'] == {
        'checkpoint': '2' * 64, 'write_report': True, 'cost_usd': .29, 'steps': 8, 'fast_steps': 0}
    assert not web.finish(qid, failure, now + 65)['ok']
    final = {'status': 'done', 'recovery_attempt': '2' * 64, 'write_report': True,
             'answer': 'Готово', 'steps': 9, 'cost_usd': .38}
    assert web.finish(qid, final, now + 66) == {'ok': True, 'status': 'done'}
    assert web.claim(now + 67, recovery=True, write_report=True) is None


@pytest.mark.parametrize('age', [0, 14 * 3600])
def test_worker_writes_report_only_from_completed_reads(bot, monkeypatch, age):
    from kultura_bot.charts import reports
    from kultura_bot.engine import agent, gateway
    site = bot.env.site
    bot.svc.config['claudehub_key'] = 'test-hub'
    calls = []

    def run(client, *, ctx, history, user_content, tool_list, **kwargs):
        calls.append(kwargs.get('text_only', False))
        if len(calls) == 1:
            ctx.spend.usd, ctx.spend.steps = .29, 8
            data = [{'role': 'user', 'content': user_content},
                    {'role': 'assistant', 'content': [use('analytics_dashboard', {}, 'receipt')]},
                    {'role': 'user', 'content': [tools.tool_result('receipt', 'Север 47 л, Юг 23 л')]}]
            raise agent.InterruptedGatewayTurn(gateway.IncompleteGatewayStream('partial'), data)
        assert ctx.report_only and history == [] and tool_list == [] and ctx.spend.steps == 8
        assert 'Север 47 л, Юг 23 л' in str(user_content)
        ctx.spend.steps += 1
        ctx.spend.usd += .05
        return agent.TurnResult(text='# Итоги\n\nПродажи по барам.\n\n## Объём\n'
                                     '| Бар | Продано, л |\n|---|---|\n| Север | 47 |\n| Юг | 23 |', messages=[])

    monkeypatch.setattr(agent, 'run_turn', run)
    site.web_queue.append(web_job(model='claude-opus-5-5', mode='report'))
    assert bot.svc.take_web_job()
    failed = site.web_finished[-1][1]
    assert failed.get('report_checkpoint') and 'retry_checkpoint' not in failed
    review = {}
    if age:
        store = bot.env.store
        dialog = store.get_dialog('web:' + TID)
        finished = int(time.time()) - age
        store.save_dialog('web:' + TID, dialog['fingerprint'], dialog['started_at'], dialog['messages'],
                          dialog['turns'], now=finished)
        review = {'source_finished_ts': finished, 'reviewed_ts': int(time.time())}
    site.web_queue.append(web_job(model='claude-opus-5-5', mode='report', recovery={
        'checkpoint': failed['report_checkpoint'], 'write_report': True, 'cost_usd': .29,
        'steps': 8, 'fast_steps': 0, **review}))
    assert bot.svc.take_web_job()
    assert calls == [False, True] and len(site.web_cards) == 1
    assert site.web_cards[0][1] == tools.REPORT_TOOL and '47' in str(site.web_cards[0][2]['report'])
    result = site.web_finished[-1][1]
    assert result['status'] == 'done' and result['write_report'] and result['steps'] == 9
    assert result['cost_usd'] == pytest.approx(.34)
    body = reports.normalize_report(site.web_cards[0][2]['report'])
    chart = reports.view({'id': 'test', 'body': body, 'created_at': ''})['sections'][0]['chart']
    assert chart['series'][0]['data'] == [47, 23] and chart['unit'] == 'л'



def test_retained_evidence_requires_a_fresh_operator_review(site_db):
    from kultura_bot import web
    old = int(time.time()) - 14 * 3600
    qid = web.ask(ADMIN, 'Итоги месяца', mode='report', now=old)['id']
    web.claim(old)
    web.finish(qid, {'status': 'error', 'error': 'server: ClaudeHub вернул незавершённый поток сообщения.',
                     'shown': 'Выполненные шаги сохранены.', 'steps': 8}, old)
    digest = '2' * 64
    assert not web.resume_failed_gateway_question(qid, digest, finished_ts=old, write_report=True)
    assert web.resume_failed_gateway_question(qid, digest, finished_ts=old, write_report=True, retained_evidence=True)
    data = web.claim(recovery=True, write_report=True)['recovery']
    assert data['source_finished_ts'] == old and abs(time.time() - data['reviewed_ts']) < 5


