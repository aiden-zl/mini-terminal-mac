"""What a DM service must provide. The chat screen only talks to this interface."""
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Chat:
    id: str
    name: str
    preview: str = ""
    unread: bool = False
    group: bool | None = None  # None when the site doesn't make it certain


class ChatList(list):
    """Chats, whether there may be more that aren't listed, and whether older() can get the site to load those."""
    cut = older = False


@dataclass(frozen=True)
class Message:
    sender: str
    text: str
    mine: bool = False
    when: str = ""


class NotSignedIn(RuntimeError):
    """The site wants a login or security check. Stop and tell the user; never retry."""


class NotSent(RuntimeError):
    """Nothing was sent, for certain. Anything else raised by send() means it may have been."""


class StoppedBeforeSend(NotSignedIn, NotSent):
    """The site wants a login, and the message certainly wasn't sent."""


class Unconfirmed(RuntimeError):
    """The message may or may not have been sent. The text says only why."""


class Backend(Protocol):
    """All methods block, and are always called from one dedicated worker thread.

    Only chats() and open_chat() may start the browser, because the user asked for those.
    """

    def chats(self) -> list[Chat]:
        """The chat list. Shows no chat, so listing can't mark anything as seen. A ChatList, if it can be cut short."""
    def older(self, wanted=None) -> list[Chat]:
        """The chat list again, after making the site load older chats: some, or until wanted(chat) is true of one.
        Only called after a ChatList with older=True, and only because the user asked."""
    def open_chat(self, chat: Chat) -> list[Message]: ...
    def messages(self) -> list[Message]:
        """The open chat's messages, oldest first, read from the page already loaded."""
    def send(self, chat: Chat, text: str) -> None:
        """Send once to exactly this chat; never retry. Raise NotSent or Unconfirmed."""
    def leave(self) -> None:
        """Show no chat, so messages arriving later aren't marked as seen. Harmless to repeat.
        If the page can't be moved off the chat, close the browser and raise."""
    def show(self) -> None:
        """Bring the browser's hidden window up."""
    def close(self) -> None: ...
