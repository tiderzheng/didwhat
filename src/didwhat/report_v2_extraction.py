"""One bounded session pool, used only when no project pool is active."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait


def extract_sessions(pipeline, project, sessions, day, request):
    p = pipeline
    concurrency = p.settings.get("concurrency", 1) if p.single_project else 1
    if concurrency == 1 or len(sessions) <= 1:
        result = []
        for session in sessions:
            result.extend(p.extract_session(project, session, day, request, allow_parallel=False))
            with p._lock:
                p.state["session_current"] += 1
            p.update()
        return result

    def extract(session):
        p.local.project_id = project["project_id"]
        p.local.dependencies = []
        with p.service.store.reuse_connection():
            facts = p.extract_session(project, session, day, request, allow_parallel=False)
        return facts, p.local.dependencies

    ordered, dependencies = [None] * len(sessions), []
    iterator = iter(enumerate(sessions))
    with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="didwhat-session") as pool:
        pending = {}
        def fill():
            while len(pending) < min(concurrency, p.dispatch_limit):
                item = next(iterator, None)
                if item is None:
                    break
                index, session = item
                pending[pool.submit(extract, session)] = index
        fill()
        try:
            while pending:
                finished, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in finished:
                    facts, refs = future.result()
                    ordered[pending.pop(future)] = facts
                    dependencies.extend(refs)
                    with p._lock:
                        p.state["session_current"] += 1
                    p.update()
                fill()
        except BaseException:
            for future in pending:
                future.cancel()
            raise
    p.local.dependencies.extend(dependencies)
    return [fact for chunk in ordered for fact in chunk]
