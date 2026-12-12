package lol.cuntrol.app.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationBarItemDefaults
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.runtime.snapshotFlow
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import lol.cuntrol.app.Status
import lol.cuntrol.core.locallyAnswered
import lol.cuntrol.core.Attention
import lol.cuntrol.core.CardSort
import lol.cuntrol.core.CockpitCard
import lol.cuntrol.core.ForMe
import lol.cuntrol.core.InboxCard
import lol.cuntrol.core.Op
import lol.cuntrol.core.OpState
import lol.cuntrol.core.Priority
import lol.cuntrol.core.Search
import lol.cuntrol.core.Seen
import lol.cuntrol.core.Sorting
import lol.cuntrol.core.SyncData

enum class Tab(val label: String) { ForMe("Für mich"), Inbox("Posteingang"), Chats("Chats"), All("Alle"), Outbox("Ausgang") }

// ---------------------------------------------------------------- login

@Composable
fun SetupScreen(initialUrl: String, initialId: String, error: String?, busy: Boolean,
                onConnect: (url: String, id: String, secret: String, credential: String) -> Unit) {
    val p = palette
    var url by rememberSaveable { mutableStateOf(initialUrl) }
    var id by rememberSaveable { mutableStateOf(initialId) }
    var secret by rememberSaveable { mutableStateOf("") }
    var credential by rememberSaveable { mutableStateOf("") }
    Column(Modifier.fillMaxSize().background(p.bg).statusBarsPadding().verticalScroll(rememberScrollState()).padding(20.dp)) {
        Text("Cuntrol", style = MaterialTheme.typography.titleLarge, color = p.ink)
        Muted("Dein Cockpit und der Posteingang, auch ohne Netz.", Modifier.padding(top = 4.dp, bottom = 16.dp))
        Surface {
            Text("Gerät verbinden", style = MaterialTheme.typography.titleMedium, color = p.ink)
            Muted("Füge den Gerätelink aus „Gerät verbinden“ im Cockpit ein (gilt 5 Minuten) oder den Zugangsschlüssel.",
                Modifier.padding(top = 4.dp, bottom = 8.dp))
            OutlinedTextField(credential, { credential = it }, Modifier.fillMaxWidth(), label = { Text("Gerätelink oder Zugangsschlüssel") },
                singleLine = true, visualTransformation = if (credential.startsWith("http")) androidx.compose.ui.text.input.VisualTransformation.None else PasswordVisualTransformation())
            OutlinedTextField(url, { url = it }, Modifier.fillMaxWidth().padding(top = 8.dp), label = { Text("Adresse") }, singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri))
            Muted("Die App nutzt diese Adresse; vom Geräte- oder Einladungslink zählt nur der Teil ab /pair/ bzw. /invite/. Leer lassen heißt: Adresse aus dem Link.", Modifier.padding(top = 2.dp))
        }
        Surface {
            Text("Tunnel (Cloudflare Access)", style = MaterialTheme.typography.titleMedium, color = p.ink)
            Muted("Nur nötig, wenn Cuntrol hinter Cloudflare Access liegt: Service-Token aus dem Cloudflare-Dashboard.",
                Modifier.padding(top = 4.dp, bottom = 8.dp))
            OutlinedTextField(id, { id = it }, Modifier.fillMaxWidth(), label = { Text("CF-Access-Client-Id") }, singleLine = true)
            OutlinedTextField(secret, { secret = it }, Modifier.fillMaxWidth().padding(top = 8.dp), label = { Text("CF-Access-Client-Secret") },
                singleLine = true, visualTransformation = PasswordVisualTransformation())
        }
        if (error != null) Text(error, color = p.err, modifier = Modifier.padding(vertical = 8.dp))
        Button(onClick = { onConnect(url, id, secret, credential) }, enabled = !busy && credential.isNotBlank(),
            modifier = Modifier.fillMaxWidth().padding(top = 8.dp)) { Text(if (busy) "Verbinde …" else "Verbinden") }
        Muted("Sitzung und Tunnel-Zugang liegen verschlüsselt mit einem Schlüssel aus dem Android Keystore. Keine Analyse, keine Tracker.",
            Modifier.padding(top = 16.dp))
    }
}

// ---------------------------------------------------------------- frame

@Composable
fun StatusLine(status: Status, data: SyncData, ops: List<Op>, onRefresh: () -> Unit, onSettings: () -> Unit, onLogin: () -> Unit) {
    val p = palette
    val waiting = ops.count { it.state.active }
    val attention = ops.count { it.state == OpState.CONFLICT || it.state == OpState.UNCLEAR || it.state == OpState.FAILED }
    Column(Modifier.fillMaxWidth().background(p.bg).statusBarsPadding().padding(start = 16.dp, end = 8.dp, top = 8.dp, bottom = 4.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(data.title.ifBlank { "Cuntrol" }, style = MaterialTheme.typography.titleLarge, color = p.ink, modifier = Modifier.weight(1f))
            if (status.syncing) CircularProgressIndicator(Modifier.padding(8.dp).size(18.dp), strokeWidth = 2.dp, color = p.accent)
            TextButton(onClick = onRefresh) { Text("Aktualisieren", color = p.accent) }
            TextButton(onClick = onSettings) { Text("⋯", color = p.ink, style = MaterialTheme.typography.titleLarge) }
        }
        val line = buildString {
            append(when (status.online) {
                true -> "Online"
                false -> "Offline"
                null -> "Verbinde …"
            })
            if (data.fetchedAt > 0) append(" · Stand ${ago(data.fetchedAt)}")
            if (waiting > 0) append(" · $waiting im Ausgang")
            if (attention > 0) append(" · $attention prüfen")
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(8.dp).clip(RoundedCornerShape(4.dp)).background(if (status.online == true) p.ok else if (status.online == false) p.warn else p.muted))
            Spacer(Modifier.padding(start = 6.dp))
            Muted(line)
        }
        if (status.authRequired) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("Die Anmeldung ist abgelaufen.", color = p.warn, style = MaterialTheme.typography.bodySmall, modifier = Modifier.weight(1f))
                TextButton(onClick = onLogin) { Text("Neu anmelden", color = p.accent) }
            }
        } else if (status.online == false && status.error.isNotBlank()) Muted(status.error.take(160))
        if (!data.outboxSupported && data.fetchedAt > 0) Text("Diese Cuntrol-Version nimmt noch keine Antworten aus der App an. Antworten warten im Ausgang.",
            color = p.warn, style = MaterialTheme.typography.bodySmall)
        data.sourceError?.let { Text(it, color = p.warn, style = MaterialTheme.typography.bodySmall, maxLines = 3) }
    }
}

/** "Für mich" (Attention.forMe) without the decisions answered from this phone: new ones on top, seen and archived ones below. */
fun forMe(data: SyncData, ops: List<Op>): ForMe {
    val local = locallyAnswered(ops, data.fetchedAt)
    val cards = withPending(data, ops)
    return Attention(cards, data.demo).forMe(cards, local)
}

/** The cards as this phone shows them: a priority or "Gesehen" tapped here counts at once, also offline. */
fun withPending(data: SyncData, ops: List<Op>): List<CockpitCard> =
    Seen.withPending(Priority.withPending(data.cards, ops), ops, data.fetchedAt)

/**
 * Scroll [state] to the card [reveal] (the one last looked at) when it is not in view.
 * [indexOf] gives its row in the list, or -1 when it is gone: then the list stays put.
 */
@Composable
fun RevealCard(state: LazyListState, reveal: String?, indexOf: (String) -> Int) {
    LaunchedEffect(reveal) {
        val id = reveal ?: return@LaunchedEffect
        snapshotFlow { state.layoutInfo.visibleItemsInfo }.first { it.isNotEmpty() }
        if (state.layoutInfo.visibleItemsInfo.any { it.key == id }) return@LaunchedEffect
        val row = indexOf(id)
        if (row >= 0) state.scrollToItem(row)
    }
}

@Composable
fun MainScreen(
    data: SyncData, ops: List<Op>, status: Status, tab: Tab, onTab: (Tab) -> Unit, focus: String?,
    onRefresh: () -> Unit, onSettings: () -> Unit, onLogin: () -> Unit,
    onCockpit: (id: String, order: List<String>) -> Unit, onInbox: (String) -> Unit, onChat: (String) -> Unit, snackbar: SnackbarHostState,
    reveal: String? = null, toast: (String) -> Unit,
) {
    val p = palette
    // A priority or "Gesehen" queued on this phone moves the card at once, also offline (also inside forMe()).
    val cards = remember(data, ops) { withPending(data, ops) }
    val a = remember(cards) { Attention(cards, data.demo) }
    val split = remember(data, ops) { forMe(data, ops) }
    // Each tab keeps its scroll position and filters while another tab or a card is shown.
    val tabs = rememberSaveableStateHolder()
    val openInbox = data.inboxCards.count { it.isOpen && !it.isChat && !it.isSmsWait && !answeredHere(it, ops) }
    val outboxCount = ops.count { it.state.active || it.state == OpState.CONFLICT || it.state == OpState.UNCLEAR || it.state == OpState.FAILED }
    val online = status.online == true
    Scaffold(
        containerColor = p.bg,
        snackbarHost = { SnackbarHost(snackbar) },
        topBar = { StatusLine(status, data, ops, onRefresh, onSettings, onLogin) },
        bottomBar = {
            NavigationBar(containerColor = p.nav) {
                Tab.entries.filter { !data.member || it !in setOf(Tab.Inbox, Tab.Chats) }.forEach { t ->
                    val count = when (t) { Tab.ForMe -> split.now.count { !a.isLow(it) }; Tab.Inbox -> openInbox; Tab.Outbox -> outboxCount; Tab.All, Tab.Chats -> 0 }
                    NavigationBarItem(selected = tab == t, onClick = { onTab(t) },
                        icon = { Text(if (count > 0) count.toString() else "·", fontWeight = FontWeight.Bold, color = if (tab == t) p.accent else p.muted) },
                        label = { Text(t.label) },
                        colors = NavigationBarItemDefaults.colors(indicatorColor = p.soft, selectedTextColor = p.ink, unselectedTextColor = p.muted))
                }
            }
        },
    ) { inner ->
        Box(Modifier.padding(inner).fillMaxSize()) {
            tabs.SaveableStateProvider(tab.name) {
                when (tab) {
                    Tab.ForMe -> ForMeTab(split, a, ops, online, toast, onCockpit, data.fetchedAt == 0L, reveal)
                    Tab.Inbox -> InboxTab(data, ops, online, focus, toast)
                    Tab.Chats -> ChatsTab(data, ops, onChat, reveal, online)
                    Tab.All -> AllTab(cards, a, ops, online, toast, onCockpit, reveal)
                    Tab.Outbox -> OutboxTab(ops, data, { onCockpit(it, listOf(it)) }, onInbox, toast)
                }
            }
        }
    }
}

// ---------------------------------------------------------------- tabs

/** Search over every card list; every word must appear (core/Search.kt). */
@Composable
fun SearchField(query: String, onQuery: (String) -> Unit, placeholder: String = "Suchen") {
    OutlinedTextField(query, onQuery, Modifier.fillMaxWidth(), placeholder = { Text(placeholder) }, singleLine = true,
        trailingIcon = if (query.isEmpty()) null else ({ TextButton(onClick = { onQuery("") }) { Text("×", color = palette.muted) } }))
}

/** Alle / Dringend / Normal / Egal. */
@Composable
fun PriorityFilter(selected: String, onSelect: (String) -> Unit) {
    val p = palette
    Row(Modifier.padding(top = 6.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        (listOf("all" to "Alle") + Priority.LEVELS.map { it to Priority.LABELS.getValue(it) }).forEach { (k, label) ->
            Text(label, color = if (selected == k) p.surface else p.ink, style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.clip(RoundedCornerShape(10.dp)).background(if (selected == k) p.accent else p.nav)
                    .clickable { onSelect(if (selected == k) "all" else k) }.padding(horizontal = 11.dp, vertical = 7.dp))
        }
    }
}

/** The order of a list ([list]: forme, all, inbox), remembered across restarts. */
@Composable
fun rememberSort(list: String): androidx.compose.runtime.MutableState<CardSort> =
    rememberSaveable(list, saver = androidx.compose.runtime.saveable.Saver({ it.value.key }, { mutableStateOf(CardSort.of(it)) })) {
        mutableStateOf(CardSort.of(lol.cuntrol.app.Repo.sort(list)))
    }

/** "Sortieren" chips: [options] defaults to every [CardSort]; [labels] renames one. The choice is stored for [list]. */
@Composable
fun SortChooser(list: String, sort: CardSort, onSort: (CardSort) -> Unit,
                options: List<CardSort> = CardSort.entries, labels: Map<CardSort, String> = emptyMap()) {
    val p = palette
    Row(Modifier.padding(top = 6.dp).horizontalScroll(rememberScrollState()).testTag("sort-$list"), horizontalArrangement = Arrangement.spacedBy(6.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Text("Sortieren", color = p.muted, style = MaterialTheme.typography.bodySmall)
        options.forEach { option ->
            Text(labels[option] ?: option.label, color = if (sort == option) p.surface else p.ink, style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.clip(RoundedCornerShape(10.dp)).background(if (sort == option) p.accent else p.nav)
                    .clickable { onSort(option); lol.cuntrol.app.Repo.setSort(list, option.key) }
                    .testTag("sort-$list-${option.key}").padding(horizontal = 10.dp, vertical = 7.dp))
        }
    }
}

/** A section header that opens and closes the cards below it. */
@Composable
fun FoldLabel(text: String, count: Int, open: Boolean, note: String = "", tag: String, onToggle: () -> Unit) {
    Row(Modifier.fillMaxWidth().clickable(onClick = onToggle).testTag(tag).padding(top = 18.dp, bottom = 4.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Text((if (open) "▾ " else "▸ ") + text, color = palette.muted, fontWeight = FontWeight.SemiBold,
            style = MaterialTheme.typography.titleSmall)
        Text("  $count" + if (note.isNotEmpty()) " $note" else "", color = palette.muted, style = MaterialTheme.typography.bodySmall)
    }
}

/**
 * "Für mich": decisions new to Veit on top. Seen and archived ones wait at the very
 * bottom under "Für später", closed by default, archived ones in their own closed
 * group. Swiping in a card follows what is shown: with "Für später" closed it ends
 * after the new ones. Search and the priority filter work on all three parts; new
 * cards with priority "Egal" fold away below the others, unless that is the filter.
 * "Sortieren" orders the cards within each part; what is new stays new.
 */
@Composable
fun ForMeTab(split: ForMe, a: Attention, ops: List<Op>, online: Boolean, toast: (String) -> Unit,
             onOpen: (id: String, order: List<String>) -> Unit, loading: Boolean, reveal: String? = null) {
    var query by rememberSaveable { mutableStateOf("") }
    var prio by rememberSaveable { mutableStateOf("all") }
    var lowOpen by rememberSaveable { mutableStateOf(false) }
    var laterOpen by rememberSaveable { mutableStateOf(false) }
    var archiveOpen by rememberSaveable { mutableStateOf(false) }
    var sort by rememberSort("forme")
    val now = Sorting.cards(Search.cockpit(split.now, query, prio), sort)
    val main = if (prio == Priority.LOW) now else now.filter { !a.isLow(it) }
    val low = if (prio == Priority.LOW) emptyList() else now.filter { a.isLow(it) }
    val lowShown = if (lowOpen) low else emptyList()
    val laterAll = Sorting.cards(Search.cockpit(split.later, query, prio), sort)
    val archivedAll = Sorting.cards(Search.cockpit(split.archived, query, prio), sort)
    val waiting = laterAll.size + archivedAll.size
    val later = if (laterOpen) laterAll else emptyList()
    val archived = if (laterOpen && archiveOpen) archivedAll else emptyList()
    val order = (main + lowShown + later + archived).map { it.id }
    val filtering = query.isNotBlank() || prio != "all"
    // Rows as laid out below, for scrolling back to the card last looked at.
    val rows = listOf("filters", "head") + main.map { it.id } + (if (low.isNotEmpty()) listOf("low-fold") else emptyList()) +
        lowShown.map { it.id } + (if (waiting > 0) listOf("later") else emptyList()) + later.map { it.id } +
        (if (laterOpen && archivedAll.isNotEmpty()) listOf("archive") else emptyList()) + archived.map { it.id }
    val state = rememberLazyListState()
    RevealCard(state, reveal) { rows.indexOf(it) }
    val anything = split.now.isNotEmpty() || split.later.isNotEmpty() || split.archived.isNotEmpty()
    LazyColumn(Modifier.testTag("list-forme"), state = state, contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp)) {
        item(key = "filters") {
            if (anything) {
                SearchField(query, { query = it }, "Für mich durchsuchen")
                PriorityFilter(prio) { prio = it }
                SortChooser("forme", sort, { sort = it })
            }
        }
        if (main.isEmpty()) item(key = "head") {
            when {
                loading -> Empty("Noch keine Daten.", "Die erste Synchronisation läuft.")
                filtering && low.isEmpty() && waiting == 0 -> Empty("Keine passenden Meldungen.", "Passe Suche oder Priorität an.")
                low.isNotEmpty() -> Empty("Gerade nichts Neues für dich.", "Neue Karten mit Priorität Egal liegen eingeklappt darunter.")
                waiting > 0 -> Empty("Gerade nichts Neues für dich.", "Gesehenes und Archiviertes liegt unten unter „Für später“.")
                else -> Empty("Gerade keine Aufgaben für dich.", "Projektmeldungen findest du unter „Alle“.")
            }
        } else item(key = "head") { SectionLabel("Hier braucht es einen nächsten Schritt", main.size) }
        items(main, key = { it.id }) { c -> CockpitCardItem(c, a, ops, online, toast) { onOpen(c.id, order) } }
        if (low.isNotEmpty()) item(key = "low-fold") {
            FoldLabel("Egal", low.size, lowOpen, "niedrige Priorität · nicht gezählt, kein Push", "low-fold") { lowOpen = !lowOpen }
        }
        items(lowShown, key = { it.id }) { c -> CockpitCardItem(c, a, ops, online, toast) { onOpen(c.id, order) } }
        if (waiting > 0) item(key = "later") {
            FoldLabel("Für später", waiting, laterOpen, "gesehen oder archiviert", "for-later") { laterOpen = !laterOpen }
        }
        items(later, key = { it.id }) { c -> CockpitCardItem(c, a, ops, online, toast) { onOpen(c.id, order) } }
        if (laterOpen && archivedAll.isNotEmpty()) item(key = "archive") {
            FoldLabel("Archiv", archivedAll.size, archiveOpen, tag = "for-later-archive") { archiveOpen = !archiveOpen }
        }
        items(archived, key = { it.id }) { c -> CockpitCardItem(c, a, ops, online, toast) { onOpen(c.id, order) } }
    }
}

@Composable
fun InboxTab(data: SyncData, ops: List<Op>, online: Boolean, focus: String?, toast: (String) -> Unit) {
    val p = palette
    var view by rememberSaveable { mutableStateOf("open") }
    var query by rememberSaveable { mutableStateOf("") }
    var sort by rememberSort("inbox")
    fun open(c: InboxCard) = if (c.isSmsWait) c.status != "Done" else c.isOpen && !answeredHere(c, ops)
    fun inView(c: InboxCard) = (c.kind != "Project" || c.isSmsWait) && when (view) {
        "hidden" -> c.dismissed
        "done" -> !c.dismissed && !open(c)
        else -> !c.dismissed && open(c)
    } && Search.matches(Search.inboxText(c), query)
    // "Standard": questions oldest first, chats with the latest question first. Otherwise the chosen order for all.
    val byAge = compareBy<InboxCard> { parseTime(it.askedAt) ?: 0 }
    fun ordered(list: List<InboxCard>) = Sorting.inbox(list.sortedWith(byAge), sort) { parseTime(it.askedAt) }
    val alarms = ordered(data.inboxCards.filter { it.isAlarm && inView(it) })
    val support = ordered(data.inboxCards.filter { it.isSupport && inView(it) })
    val todos = ordered(data.inboxCards.filter { it.isTodo && inView(it) })
    val sms = ordered(data.inboxCards.filter { it.isSmsWait && inView(it) })
    val claude = data.inboxCards.filter { it.isClaude && inView(it) }
    val parents = data.inboxCards.filter { it.isChat }.associateBy { it.chat }
    val latest = { e: Map.Entry<String, List<InboxCard>> -> e.value.maxOf { parseTime(it.askedAt) ?: 0 } }
    val chats = claude.groupBy { it.chat }.entries.let { groups ->
        when (sort) {
            CardSort.OLDEST -> groups.sortedBy(latest)
            CardSort.PROJECT -> groups.sortedByDescending(latest).sortedBy { e -> (parents[e.key]?.chatTitle ?: e.value.first().chatTitle).lowercase() }
            else -> groups.sortedByDescending(latest)
        }
    }
    val state = rememberLazyListState()
    // A tapped notification picks the card's view and clears the search, so nothing hides the card;
    // the scroll below then runs on the lists of that view.
    var scrollTo by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(focus) {
        if (focus == null) return@LaunchedEffect
        val target = data.inboxCard(focus) ?: return@LaunchedEffect
        query = ""
        view = if (target.dismissed) "hidden" else if (open(target)) "open" else "done"
        scrollTo = focus
    }
    LaunchedEffect(scrollTo, view, query) {
        // Scroll the notification's card into view: count rows the same way they are laid out below.
        val target = scrollTo?.let { data.inboxCard(it) } ?: return@LaunchedEffect
        if (query.isNotEmpty()) return@LaunchedEffect
        // Rows: header item, then the sections in the order below.
        val order = listOf(alarms, support, todos, sms).flatMap { list -> if (list.isEmpty()) emptyList() else listOf<InboxCard?>(null) + list } +
            (if (chats.isEmpty()) emptyList() else listOf<InboxCard?>(null) + chats.map { it.value.first() })
        val row = order.indexOfFirst { it?.id == target.id || (target.isClaude && it?.chat == target.chat) }
        if (row >= 0) state.scrollToItem(row + 1)
        scrollTo = null // after the scroll: it is this effect's own key
    }
    LazyColumn(state = state, contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp)) {
        item {
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                listOf("open" to "Offen", "done" to "Erledigt", "hidden" to "Ausgeblendet").forEach { (k, label) ->
                    Text(label, color = if (view == k) p.surface else p.ink, modifier = Modifier.clip(RoundedCornerShape(10.dp))
                        .background(if (view == k) p.inboxAccent else p.nav).clickable { view = k }.padding(horizontal = 12.dp, vertical = 8.dp))
                }
            }
            Box(Modifier.padding(top = 6.dp)) { SearchField(query, { query = it }, "Posteingang durchsuchen") }
            SortChooser("inbox", sort, { sort = it }, labels = mapOf(CardSort.PRIORITY to "Standard", CardSort.PROJECT to "Projekt/Chat"))
            if (data.feederErrors.isNotEmpty()) Text("Achtung: " + data.feederErrors.joinToString(" · "), color = p.warn,
                style = MaterialTheme.typography.bodySmall, modifier = Modifier.padding(top = 8.dp))
        }
        if (alarms.isNotEmpty()) item { SectionLabel("Störungen im Support", alarms.size) }
        items(alarms, key = { "a:" + it.id }) { SupportInfoCardItem(it, ops, online, it.id == focus, toast) }
        if (support.isNotEmpty()) item { SectionLabel("NEBULITE Support", support.size) }
        items(support, key = { "s:" + it.id }) { SupportCardItem(it, ops, online, it.id == focus, toast) }
        if (todos.isNotEmpty()) item { SectionLabel("Zu erledigen", todos.size) }
        items(todos, key = { "t:" + it.id }) { SupportInfoCardItem(it, ops, online, it.id == focus, toast) }
        if (sms.isNotEmpty()) item { SectionLabel("Wartet auf SMS", sms.size) }
        items(sms, key = { "w:" + it.id }) { SupportInfoCardItem(it, ops, online, it.id == focus, toast) }
        if (chats.isNotEmpty()) item { SectionLabel("Claude-Chats", claude.size) }
        items(chats, key = { "c:" + it.key }) { (chat, list) -> ChatGroup(parents[chat], list, ops, online, focus, toast) }
        if (alarms.isEmpty() && support.isEmpty() && todos.isEmpty() && sms.isEmpty() && chats.isEmpty())
            item { Empty(if (query.isNotBlank()) "Keine Treffer für „${query.trim()}“." else if (view == "open") "Nichts offen. 🎉" else "Hier ist nichts.") }
    }
}

@Composable
fun AllTab(all: List<CockpitCard>, a: Attention, ops: List<Op>, online: Boolean, toast: (String) -> Unit,
           onOpen: (id: String, order: List<String>) -> Unit, reveal: String? = null) {
    var query by rememberSaveable { mutableStateOf("") }
    var prio by rememberSaveable { mutableStateOf("all") }
    var archived by rememberSaveable { mutableStateOf(false) }
    var sort by rememberSort("all")
    val cards = Sorting.cards(Search.cockpit(all.filter { it.archived == archived }, query, prio)
        .sortedWith(compareByDescending<CockpitCard> { a.urgencyRank(it) }.thenByDescending { it.unread }.thenByDescending { it.verifiedAt }), sort)
    val lanes = (Attention.STATUS_LABELS.keys.map { s -> s to cards.filter { it.status == s } } +
        listOf("?" to cards.filter { it.status !in Attention.STATUS_LABELS })).filter { it.second.isNotEmpty() }
    // Rows as laid out below: search, then per lane its label and its cards. Swiping follows the same order.
    val rows = listOf("search") + lanes.flatMap { (s, list) -> listOf("lane:$s") + list.map { it.id } }
    val order = lanes.flatMap { (_, list) -> list.map { it.id } }
    val state = rememberLazyListState()
    RevealCard(state, reveal) { rows.indexOf(it) }
    LazyColumn(Modifier.testTag("list-all"), state = state, contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp)) {
        item(key = "search") {
            SearchField(query, { query = it })
            PriorityFilter(prio) { prio = it }
            SortChooser("all", sort, { sort = it })
            Row(verticalAlignment = Alignment.CenterVertically) {
                Muted("${cards.size} Meldungen", Modifier.weight(1f))
                QuietButton(if (archived) "Aktive zeigen" else "Archiv zeigen") { archived = !archived }
            }
        }
        for ((status, list) in lanes) {
            item(key = "lane:$status") { SectionLabel(Attention.STATUS_LABELS[status] ?: "Sonstige", list.size) }
            items(list, key = { it.id }) { c -> CockpitCardItem(c, a, ops, online, toast) { onOpen(c.id, order) } }
        }
    }
}

@Composable
fun OutboxTab(ops: List<Op>, data: SyncData, onCockpit: (String) -> Unit, onInbox: (String) -> Unit, toast: (String) -> Unit) {
    val waiting = ops.filter { it.state.active }
    val check = ops.filter { it.state == OpState.CONFLICT || it.state == OpState.UNCLEAR || it.state == OpState.FAILED }
    val done = ops.filter { it.state == OpState.DONE && it.kind != lol.cuntrol.core.OpKind.SEEN }.sortedByDescending { it.updatedAt }.take(50)
    LazyColumn(contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp)) {
        item {
            Muted("Hier liegt alles, was du in der App beantwortet oder angestoßen hast. Ohne Netz wartet es hier und geht genau einmal raus, " +
                "sobald Cuntrol erreichbar ist. Hat sich die Karte inzwischen geändert, wird nichts gesendet: Das steht dann unter „Prüfen“.")
        }
        if (ops.isEmpty()) item { Empty("Der Ausgang ist leer.") }
        if (check.isNotEmpty()) item { SectionLabel("Prüfen", check.size) }
        items(check, key = { it.opId }) { OutboxRow(it, data, onCockpit, onInbox, toast) }
        if (waiting.isNotEmpty()) item { SectionLabel("Wartet", waiting.size) }
        items(waiting, key = { it.opId }) { OutboxRow(it, data, onCockpit, onInbox, toast) }
        if (done.isNotEmpty()) item { SectionLabel("Gesendet", done.size) }
        items(done, key = { it.opId }) { OutboxRow(it, data, onCockpit, onInbox, toast) }
    }
}

@Composable
fun OutboxRow(op: Op, data: SyncData, onCockpit: (String) -> Unit, onInbox: (String) -> Unit, toast: (String) -> Unit) {
    val inbox = op.kind.wire.startsWith("inbox_")
    val exists = if (inbox) data.inboxCard(op.cardId) != null else data.card(op.cardId) != null
    Column {
        OpLine(op, showCard = true)
        Row {
            if (exists) LinkButton("Karte öffnen") { if (inbox) onInbox(op.cardId) else onCockpit(op.cardId) }
            if (op.state == OpState.QUEUED) QuietButton("Zurückziehen") {
                toast(if (lol.cuntrol.app.Repo.discard(op)) "Zurückgezogen. Nichts gesendet." else "Wird gerade gesendet.")
            }
            if (op.state.final) QuietButton("Aus der Liste entfernen") { lol.cuntrol.app.Repo.discard(op) }
        }
    }
}

// ---------------------------------------------------------------- settings

@Composable
fun SettingsScreen(status: Status, data: SyncData, ops: List<Op>, pushInfo: String, theme: String,
                   onPush: () -> Unit, onTheme: (String) -> Unit, onSignOut: () -> Unit, onBack: () -> Unit) {
    val p = palette
    var confirmOut by remember { mutableStateOf(false) }
    val settings = lol.cuntrol.app.Repo.settings
    Column(Modifier.fillMaxSize().background(p.bg).statusBarsPadding().verticalScroll(rememberScrollState()).padding(16.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            TextButton(onClick = onBack) { Text("‹ Zurück", color = p.muted) }
            Text("Einstellungen", style = MaterialTheme.typography.titleLarge, color = p.ink)
        }
        Surface {
            Text("Verbindung", style = MaterialTheme.typography.titleMedium, color = p.ink)
            Muted("Adresse: ${settings.baseUrl}", Modifier.padding(top = 4.dp))
            Muted("Tunnel-Zugang: " + if (settings.accessClientId != null) "eingerichtet" else "keiner")
            Muted("Zuletzt synchronisiert: " + if (data.fetchedAt > 0) clock(data.fetchedAt) else "noch nie")
            if (status.error.isNotBlank()) Muted("Letzter Fehler: ${status.error.take(200)}")
        }
        Surface {
            Text("Benachrichtigungen", style = MaterialTheme.typography.titleMedium, color = p.ink)
            Muted(pushInfo, Modifier.padding(top = 4.dp))
            Outline("Push erneut einrichten", onClick = onPush)
            Muted("Ohne Push prüft Cuntrol etwa alle 15 Minuten im Hintergrund auf neue Fragen.", Modifier.padding(top = 6.dp))
        }
        Surface {
            Text("Darstellung", style = MaterialTheme.typography.titleMedium, color = p.ink)
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp), modifier = Modifier.padding(top = 6.dp)) {
                listOf("system" to "Wie System", "light" to "Hell", "dark" to "Violett").forEach { (k, label) ->
                    Text(label, color = if (theme == k) p.surface else p.ink, modifier = Modifier.clip(RoundedCornerShape(10.dp))
                        .background(if (theme == k) p.accent else p.nav).clickable { onTheme(k) }.padding(horizontal = 12.dp, vertical = 8.dp))
                }
            }
        }
        Surface {
            Text("Datenschutz", style = MaterialTheme.typography.titleMedium, color = p.ink)
            Muted("Alle Karten, Antworten und Zugänge liegen verschlüsselt auf dem Telefon (AES-256-GCM, Schlüssel im Android Keystore). " +
                "Keine Sicherung in die Cloud, keine Analyse, keine Tracker.", Modifier.padding(top = 4.dp))
        }
        Surface {
            Text("Abmelden", style = MaterialTheme.typography.titleMedium, color = p.ink)
            Muted("Löscht alle Daten der App auf diesem Telefon.", Modifier.padding(top = 4.dp))
            Outline("Abmelden und löschen") { confirmOut = true }
        }
        Muted("Cuntrol für Android ${lol.cuntrol.app.BuildConfigInfo.version}", Modifier.padding(top = 12.dp))
    }
    if (confirmOut) {
        val waiting = ops.count { it.state.active }
        ConfirmSend("Abmelden?", if (waiting > 0) "$waiting Antwort(en) im Ausgang sind noch nicht gesendet und gehen verloren." else "Alle Daten der App werden gelöscht.",
            confirm = "Abmelden", onConfirm = onSignOut, onDismiss = { confirmOut = false })
    }
}
