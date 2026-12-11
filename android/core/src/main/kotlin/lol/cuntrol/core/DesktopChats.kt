package lol.cuntrol.core

import org.json.JSONObject

/**
 * Claude Desktop chats on srv0 (server: cuntrol/claude_chats.py). Both Claude accounts
 * are listed together; [account] says which one a chat belongs to. The list and the
 * messages are read live when the screen is open, never kept on the phone.
 */
data class DesktopChat(
    val id: String, val title: String, val project: String, val account: String,
    /** Seconds since the epoch. */
    val lastActivity: Long,
    /** wake (open in Claude Desktop), busy (Claude works), idle (no Claude process). */
    val state: String, val stateText: String, val canSend: Boolean, val starred: Boolean,
) {
    companion object {
        fun of(j: JSONObject) = DesktopChat(
            id = j.text("id"), title = j.text("title").ifBlank { "Claude-Chat" }, project = j.text("project"),
            account = j.text("account"), lastActivity = j.optLong("last_activity"), state = j.text("state"),
            stateText = j.text("state_text"), canSend = j.bool("can_send") == true, starred = j.bool("starred") == true,
        )
    }
}

data class DesktopMessage(
    val id: String,
    /** "me" or "claude". */
    val role: String, val text: String,
    /** Seconds since the epoch. */
    val at: Long,
    /** desktop, cuntrol, cli or claude. */
    val via: String,
    /** For messages sent from Cuntrol: queued, running, delivered, failed. */
    val state: String, val stateText: String, val error: String,
) {
    companion object {
        fun of(j: JSONObject) = DesktopMessage(
            id = j.text("id"), role = j.text("role"), text = j.text("text"), at = j.optLong("at"), via = j.text("via"),
            state = j.text("state"), stateText = j.text("state_text"), error = j.text("error"),
        )
    }
}

data class DesktopChatList(val chats: List<DesktopChat>) {
    companion object {
        fun of(j: JSONObject) = DesktopChatList(j.arr("chats").objects().map(DesktopChat::of))
    }
}

data class DesktopChatView(val chat: DesktopChat, val messages: List<DesktopMessage>, val more: Boolean) {
    companion object {
        fun of(j: JSONObject) = DesktopChatView(
            DesktopChat.of(j.obj("chat") ?: JSONObject()), j.arr("messages").objects().map(DesktopMessage::of),
            j.bool("more") == true,
        )
    }
}

/** What a read of the Desktop chats gave: data, or a sentence why not. */
sealed interface DesktopRead<out T> {
    data class Ok<T>(val value: T) : DesktopRead<T>
    data class Failed(val reason: String) : DesktopRead<Nothing>
}
