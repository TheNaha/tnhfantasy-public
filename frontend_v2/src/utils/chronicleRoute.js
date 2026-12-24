export function ownerPath(run, mode = 'speak') {
    if (run?.chat_id) return `/chat/${encodeURIComponent(run.chat_id)}${mode === 'write' ? '?mode=write' : ''}`;
    return run?.story_id ? `/story/${encodeURIComponent(run.story_id)}` : null;
}
