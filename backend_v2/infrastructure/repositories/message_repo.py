from sqlmodel import Session, select

from core.entities import Chat, Message


def thread_scope(branch_id: str | None):
    """The predicate that confines a `Message` query to ONE thread.

    `None` is not "no filter": it is the ORIGINAL thread, `branch_id IS NULL`.
    `create_branch` copies messages with their originals' `chat_id` AND
    `created_at`, so a read without this predicate returns every branch's
    copies interleaved among equal timestamps — the model receives the
    conversation repeated, and a rollback deletes a branch the user built.

    Five copies of this expression existed (here, `chats._branch_scope`, the
    Illustrator, memory extraction and the Updater) and each carried a
    docstring pointing at the others; the two paid-path reads had already
    drifted once. This is the one definition.
    """
    return (Message.branch_id == branch_id) if branch_id is not None else Message.branch_id.is_(None)


def resolve_effective_branch(session: Session, chat_id: str, branch_id: str | None) -> str | None:
    """The branch a read for `chat_id` should actually scope to.

    An explicit `branch_id` always wins. With none, a forked chat's copied
    prefix lives on `Chat.active_branch_id` (recorded by `fork_chat_at`), so
    that pointer is the thread being read; every other chat falls back to
    the original thread (`None` → `branch_id IS NULL` in `thread_scope`).
    This is the one place the fallback lives — the route read, the
    repository, and the paid-path services (Updater, memory extraction,
    Illustrator) all resolve through here instead of trusting callers to
    thread a branch id through job metadata.
    """
    if branch_id is not None:
        return branch_id
    chat = session.get(Chat, chat_id)
    return getattr(chat, "active_branch_id", None) if chat is not None else None


class MessageRepository:
    # A chat with no explicit limit must never return its entire history.
    #
    # The default was `limit=None`, i.e. "every message in the chat", and two
    # callers relied on it: the context build and the scene-job prep. Both then
    # used only a slice of the result — `prune_context` keeps the most recent
    # `MAX_CONTEXT_MESSAGES` (200), and the scene prep keeps the last 10 — so the
    # database was asked to materialise and ORM-instantiate the whole transcript
    # to hand back a window of it. On a long roleplay that is thousands of rows
    # per send, on the event loop's thread, before any budget is applied.
    #
    # This is the same number `chats.py` already imports and honours in four
    # other places, so the cap is now applied at the repository rather than
    # remembered per call site. `DEFAULT_LIMIT` is deliberately generous: the
    # point is a ceiling, not a change of behaviour for normal chats.
    DEFAULT_LIMIT = 200

    def __init__(self, session: Session):
        self.session = session

    def list_by_chat(
        self,
        chat_id: str,
        limit: int | None = None,
        offset: int | None = None,
        *,
        newest_first: bool = False,
        branch_id: str | None = None,
    ) -> list[Message]:
        """Return one thread's messages in chronological order, most recent `limit`.

        `newest_first` keeps only the newest `limit` rows, which is what a
        caller that wants the tail actually needs; the default stays "the oldest
        `limit` rows" so existing pagination semantics are unchanged.

        `branch_id` is the branch filter, and it is NOT optional in the sense of
        "off when omitted": `None` means the ORIGINAL thread, spelled
        `branch_id IS NULL`. This is exactly what `GET /chats/{id}/messages`
        does with its own `branch_id` query parameter (`_branch_scope` in
        `chats.py` is the same rule), and it is the only safe default for a
        read that feeds an LLM. `create_branch` copies messages with their
        originals' `chat_id` AND `created_at`, so an unfiltered read returns
        every branch's copies interleaved among equal timestamps — the model
        receives the conversation duplicated, which the read route was already
        fixed for and the two paid-path reads were not.
        """
        thread = thread_scope(resolve_effective_branch(self.session, chat_id, branch_id))
        if newest_first:
            stmt = (
                select(Message)
                .where(Message.chat_id == chat_id, thread)
                .order_by(Message.created_at.desc())
                .limit(limit if limit is not None else self.DEFAULT_LIMIT)
            )
            rows = self.session.exec(stmt).all()
            return list(reversed(rows))

        stmt = select(Message).where(Message.chat_id == chat_id, thread).order_by(Message.created_at)
        stmt = stmt.limit(limit if limit is not None else self.DEFAULT_LIMIT)
        if offset is not None:
            stmt = stmt.offset(offset)
        return self.session.exec(stmt).all()
