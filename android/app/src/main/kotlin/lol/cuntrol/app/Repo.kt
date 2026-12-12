package lol.cuntrol.app

import android.content.Context
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import lol.cuntrol.core.Attention
import lol.cuntrol.core.CockpitCard
import lol.cuntrol.core.CuntrolClient
import lol.cuntrol.core.InboxCard
import lol.cuntrol.core.LoginResult
import lol.cuntrol.core.OkHttpHttp
import lol.cuntrol.core.Op
import lol.cuntrol.core.OpState
import lol.cuntrol.core.Outbox
import lol.cuntrol.core.PaperclipAnswer
import lol.cuntrol.core.SyncData
import lol.cuntrol.core.SyncResult
import lol.cuntrol.core.answeredHereKeys
import lol.cuntrol.core.imagesOf
import lol.cuntrol.core.planNotifications
import lol.cuntrol.core.questionsOf
import org.json.JSONObject

data class Status(
    val loggedIn: Boolean = false,
    /** null: not tried yet in this process. */
    val online: Boolean? = null,
    val syncing: Boolean = false,
    val lastSync: Long = 0,
    val error: String = "",
    val authRequired: Boolean = false,
)

/** The app's single source of truth: cached sync data, the outbox and the connection state. */
object Repo {
    private val background = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private lateinit var context: Context
    lateinit var db: Db; private set
    lateinit var settings: Settings; private set
    lateinit var outbox: Outbox; private set
    lateinit var client: CuntrolClient; private set
    private lateinit var cache: SealedFile

    private val _data = MutableStateFlow(SyncData.empty())
    val data: StateFlow<SyncData> = _data
    private val _ops = MutableStateFlow<List<Op>>(emptyList())
    val ops: StateFlow<List<Op>> = _ops
    private val _status = MutableStateFlow(Status())
    val status: StateFlow<Status> = _status

    private val syncLock = Mutex()

    fun init(appContext: Context) {
        context = appContext
        db = Db(appContext)
        settings = Settings(db)
        outbox = Outbox(SqlOutboxStore(db))
        client = CuntrolClient(OkHttpHttp(), { settings.server() }, settings)
        val sealer by lazy { db.dataSealer() }
        cache = SealedFile(java.io.File(appContext.filesDir, "sync.bin")) { sealer }
        cache.read()?.let { cached -> runCatching { _data.value = SyncData(JSONObject(cached)) } }
        outbox.recover()
        refreshOps()
        _status.value = Status(loggedIn = settings.session != null, lastSync = _data.value.fetchedAt)
    }

    fun refreshOps() { _ops.value = outbox.all() }

    fun attention(d: SyncData = data.value) = Attention(d.cards, d.demo)

    // ------------------------------------------------------------ login

    suspend fun connect(baseUrl: String, accessId: String, accessSecret: String, credential: String): String? = withContext(Dispatchers.IO) {
        val value = credential.trim()
        val marker = listOf("/pair/", "/invite/").firstOrNull { value.startsWith("http") && it in value }
        val pairing = marker != null
        // The device link names the cockpit's pairing origin, which may be tailnet-only.
        // The address field wins; the link's own origin is used only when it is empty.
        settings.baseUrl = baseUrl.ifBlank { if (marker != null) value.substringBefore(marker) else Settings.DEFAULT_URL }
        settings.accessClientId = accessId
        settings.accessClientSecret = accessSecret
        settings.session = null
        val result = if (pairing) client.pair(value) else client.login(value)
        when (result) {
            LoginResult.Ok -> { _status.value = _status.value.copy(loggedIn = true, authRequired = false, error = ""); null }
            is LoginResult.Rejected -> result.reason
            is LoginResult.Offline -> "Keine Verbindung zu ${settings.baseUrl}: ${result.reason}"
        }
    }

    /** Sign out. Answers still waiting would be lost, so the UI asks first. */
    fun signOut() {
        val hadPush = settings.pushRegistered != null
        cache.delete()
        Images.clear(context)
        Files.clear(context)
        db.clearAll()
        _data.value = SyncData.empty()
        refreshOps()
        _status.value = Status()
        Notifier.cancelAll(context)
        if (hadPush) Push.unregister()
    }

    /** The session was rejected: show the login, but keep cache and outbox for after the new login. */
    fun signOutSessionOnly() {
        settings.session = null
        _status.value = _status.value.copy(loggedIn = false)
    }

    // ------------------------------------------------------------ sync

    /** Send what waits, then fetch the current state. Safe to call from UI, worker and push at once. */
    suspend fun sync(): Status = withContext(Dispatchers.IO) {
        if (settings.session == null) return@withContext _status.value.copy(loggedIn = false)
        val result = syncLock.withLock {
            _status.value = _status.value.copy(syncing = true)
            val before = outbox.all().associateBy { it.opId }
            val drained = outbox.drain(client)
            outbox.prune()
            refreshOps()
            var status = _status.value.copy(loggedIn = true, authRequired = drained.authRequired)
            if (!drained.authRequired) {
                status = when (val r = client.sync(_data.value.etag.ifEmpty { null })) {
                    is SyncResult.Fresh -> {
                        val fresh = r.data.withFetchedAt(System.currentTimeMillis())
                        cache.write(fresh.json.toString())
                        _data.value = fresh
                        status.copy(online = true, lastSync = fresh.fetchedAt, error = "")
                    }
                    SyncResult.Unchanged -> {
                        val now = System.currentTimeMillis()
                        _data.value = _data.value.withFetchedAt(now)
                        status.copy(online = true, lastSync = now, error = "")
                    }
                    SyncResult.AuthRequired -> status.copy(authRequired = true, error = "Bitte neu anmelden.")
                    is SyncResult.Offline -> status.copy(online = false, error = r.reason)
                    is SyncResult.Failed -> status.copy(online = false, error = r.reason)
                }
            }
            // Answers given while this sync ran go out now, not in fifteen minutes.
            if (status.online == true && outbox.all().any { it.state == OpState.QUEUED }) {
                outbox.drain(client)
                refreshOps()
            }
            val finished = outbox.all().filter { it.state.final && before[it.opId]?.state?.active == true }
            Notifier.outboxResults(context, finished)
            updateNotifications()
            status = status.copy(syncing = false)
            _status.value = status
            status
        }
        // Outside the lock: pictures and the FCM token may take a while and must not hold up other syncs.
        if (result.online == true) {
            runCatching { addPictures() }
            runCatching { Push.ensureRegistered(context, _data.value) }
            runCatching { AppUpdater.check(context, _data.value.appUpdate, client, settings) }
        }
        result
    }

    private fun updateNotifications() {
        val d = _data.value
        if (d.fetchedAt == 0L) return
        val stored = db.get("notified")
        val previous = stored?.let { s -> JSONObject(s).let { j -> j.keys().asSequence().associateWith { j.getLong(it) } } } ?: emptyMap()
        val ops = outbox.all()
        val plan = planNotifications(previous, questionsOf(d, ops, attention(d)), firstRun = stored == null, now = System.currentTimeMillis(),
            answeredHere = answeredHereKeys(d, ops))
        Notifier.apply(context, plan)
        db.put("notified", JSONObject(plan.notified as Map<*, *>).toString())
    }

    /**
     * Pictures for questions in the shade: the alert went out with text and buttons;
     * fetched pictures are added with a silent update. A notification the owner swiped
     * away stays away. Pictures no card refers to any more are dropped.
     */
    private fun addPictures() {
        val d = _data.value
        for (q in questionsOf(d, outbox.all(), attention(d))) {
            if (q.images.isEmpty() || !Notifier.isShowing(context, q.key)) continue
            val missing = q.images.filter { !Images.has(context, it.url) }
            if (missing.isEmpty()) continue
            val fetched = missing.count { Images.ensure(context, it.url) }
            if (fetched > 0 && Notifier.isShowing(context, q.key)) Notifier.post(context, q, silent = true)
        }
        // Videos of open questions up to 25 MB on Wi-Fi, so the card shows their first frame at once.
        val cm = context.getSystemService(android.net.ConnectivityManager::class.java)
        if (cm != null && !cm.isActiveNetworkMetered) {
            val open = questionsOf(d, outbox.all(), attention(d)).map { it.target.id }.toSet()
            d.cards.filter { it.id in open }.flatMap { lol.cuntrol.core.videosOf(it) }
                .filter { it.size in 1..(25L shl 20) && !Files.has(context, it) }.take(4)
                .forEach { Files.ensure(context, it) }
        }
        Images.prune(context, d.cards.flatMap { imagesOf(it, max = 64) }.map { it.url })
        Files.prune(context, d.cards.flatMap { lol.cuntrol.core.filesOf(it) }.map { it.url })
    }

    // ------------------------------------------------------------ actions (all queued, sent when online)

    /**
     * Enqueue an op. Only the ledger write happens on the caller's thread; the outbox
     * list, notifications and sending follow in the background, so a tap never waits
     * for them (they read the whole ledger and every open card).
     */
    private fun queued(block: () -> Op?): Op? {
        val op = block()
        background.launch {
            runCatching { refreshOps() }
            if (op != null) {
                // Send now while the app runs: WorkManager may start the job seconds later.
                // It stays scheduled as the fallback (app closed, no network); a second sync finds nothing to send.
                Work.sendSoon(context)
                if (this@Repo::settings.isInitialized) sync() else runCatching { updateNotifications() }
            } else {
                runCatching { updateNotifications() }
            }
        }
        return op
    }

    fun reply(card: CockpitCard, text: String) = queued { outbox.reply(card, text) }
    fun claudeMessage(chat: lol.cuntrol.core.DesktopChat, text: String) = queued { outbox.claudeMessage(chat, text) }

    /** Claude Desktop chats, read live (never cached on the phone). */
    suspend fun desktopChats() = withContext(Dispatchers.IO) { client.desktopChats() }
    suspend fun desktopChat(id: String, limit: Int) = withContext(Dispatchers.IO) { client.desktopChat(id, limit) }
    fun paperclipAnswer(card: CockpitCard, answer: PaperclipAnswer) = queued { outbox.paperclipAnswer(card, answer) }
    fun archive(card: CockpitCard, archived: Boolean) = queued { outbox.archive(card, archived) }
    fun seen(card: CockpitCard) = queued { outbox.seen(card) }
    fun priority(card: CockpitCard, level: String) = queued { outbox.priority(card, level) }
    fun answer(card: InboxCard, option: Int?, text: String?) = queued { outbox.inboxAnswer(card, option, text) }
    fun openOnHost(card: InboxCard) = queued { outbox.inboxOpen(card) }
    fun openOnHost(card: CockpitCard) = queued { outbox.cockpitOpen(card) }
    fun dismiss(card: InboxCard, undo: Boolean) = queued { outbox.inboxDismiss(card, undo) }
    /** A server choice on the card; `text` carries what Veit typed with it, else the label. */
    fun replyChoice(card: CockpitCard, text: String, choice: lol.cuntrol.core.OfferChoice) =
        queued { outbox.reply(card, text, label = choice.label, choice = choice.id) }

    fun discard(op: Op): Boolean = outbox.discard(op.opId).also { refreshOps() }

    /** The order Veit chose for a list, kept across restarts. Null before [init] (previews, tests). */
    fun sort(list: String): String? = if (this::settings.isInitialized) settings.sort(list) else null
    fun setSort(list: String, key: String) { if (this::settings.isInitialized) settings.setSort(list, key) }
}
