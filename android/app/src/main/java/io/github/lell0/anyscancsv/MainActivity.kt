package io.github.lell0.anyscancsv

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.List
import androidx.compose.material.icons.filled.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.drawIntoCanvas
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.FileProvider
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import rikka.shizuku.Shizuku
import java.io.File
import java.time.LocalDate
import java.time.format.DateTimeFormatter

class MainActivity : ComponentActivity() {
    private val openName = mutableStateOf<String?>(null)
    private val incoming = mutableStateOf<List<Uri>>(emptyList())

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        Sync.ensureChannel(this)
        Sync.schedule(this)
        handle(intent)
        setContent { AppTheme { App(openName, incoming) } }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handle(intent)
    }

    private fun handle(i: Intent?) {
        i ?: return
        i.getStringExtra("open")?.let { openName.value = it }
        val uris = when (i.action) {
            Intent.ACTION_SEND -> listOfNotNull(i.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java))
            Intent.ACTION_SEND_MULTIPLE -> i.getParcelableArrayListExtra(Intent.EXTRA_STREAM, Uri::class.java) ?: emptyList()
            Intent.ACTION_VIEW -> listOfNotNull(i.data)
            else -> emptyList()
        }
        if (uris.isNotEmpty()) incoming.value = uris
    }
}

@Composable
fun AppTheme(content: @Composable () -> Unit) {
    val ctx = LocalContext.current
    val dark = isSystemInDarkTheme()
    val scheme = if (Build.VERSION.SDK_INT >= 31) {
        if (dark) dynamicDarkColorScheme(ctx) else dynamicLightColorScheme(ctx)
    } else if (dark) darkColorScheme() else lightColorScheme()
    MaterialTheme(colorScheme = scheme, content = content)
}

sealed class Screen {
    data object Home : Screen()
    data class Detail(val name: String) : Screen()
    data object Settings : Screen()
    data object Reports : Screen()
}

class UiState(val ctx: Context) {
    val lib = Library.get(ctx)
    var entries by mutableStateOf(lib.entries())
    var syncing by mutableStateOf(false)
    var status by mutableStateOf("")
    var lastResult by mutableStateOf<SyncResult?>(null)
    var version by mutableIntStateOf(0)

    fun reload() {
        entries = lib.entries()
        version++
    }

    fun entry(name: String) = entries.firstOrNull { it.file.name == name }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun App(openName: MutableState<String?>, incoming: MutableState<List<Uri>>) {
    val ctx = LocalContext.current
    val st = remember { UiState(ctx) }
    var screen by remember { mutableStateOf<Screen>(Screen.Home) }
    val snack = remember { SnackbarHostState() }
    val scope = rememberCoroutineScope()

    fun toast(msg: String) = scope.launch { snack.currentSnackbarData?.dismiss(); snack.showSnackbar(msg) }

    fun sync(manual: Boolean) {
        if (st.syncing) return
        st.syncing = true
        scope.launch {
            val res = withContext(Dispatchers.IO) { Sync.run(ctx) }
            st.syncing = false
            st.lastResult = res
            st.status = statusText(ctx, res)
            if (res.newReports.isNotEmpty()) toast("${res.newReports.size} Anyscan report(s) copied: see Reports")
            if (res.labelled.isNotEmpty() && res.newFiles.isEmpty()) st.reload()
            if (res.newFiles.isNotEmpty()) {
                st.reload()
                toast(if (res.newFiles.size == 1) "New recording: ${res.newFiles[0].nameWithoutExtension}" else "${res.newFiles.size} new recordings")
            } else if (manual) toast(res.error ?: st.status)
        }
    }

    LaunchedEffect(openName.value) {
        openName.value?.let { st.reload(); screen = Screen.Detail(it); openName.value = null }
    }
    LaunchedEffect(incoming.value) {
        val uris = incoming.value
        if (uris.isEmpty()) return@LaunchedEffect
        incoming.value = emptyList()
        val (n, err) = withContext(Dispatchers.IO) { importUris(ctx, uris) }
        st.reload()
        toast(err ?: if (n > 0) "Imported $n recording${if (n > 1) "s" else ""}" else "Already in the library")
    }
    // Keep checking while the app is open.
    LaunchedEffect(Unit) {
        while (true) {
            sync(false)
            delay(15_000)
        }
    }
    val notifPerm = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {}
    LaunchedEffect(Unit) {
        if (Build.VERSION.SDK_INT >= 33 && ctx.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED)
            notifPerm.launch(Manifest.permission.POST_NOTIFICATIONS)
    }

    Box(Modifier.fillMaxSize()) {
        when (val s = screen) {
            is Screen.Home -> HomeScreen(st, onOpen = { screen = Screen.Detail(it) }, onSettings = { screen = Screen.Settings },
                onSync = { sync(true) }, onReports = { screen = Screen.Reports }, toast = { toast(it) })
            is Screen.Reports -> {
                BackHandler { screen = Screen.Home }
                ReportsScreen(st, onBack = { screen = Screen.Home })
            }
            is Screen.Detail -> {
                BackHandler { screen = Screen.Home }
                val e = st.entry(s.name)
                if (e == null) LaunchedEffect(s.name) { screen = Screen.Home }
                else DetailScreen(st, e, onBack = { screen = Screen.Home }, toast = { toast(it) })
            }
            is Screen.Settings -> {
                BackHandler { screen = Screen.Home }
                SettingsScreen(onBack = { screen = Screen.Home; sync(false) }, toast = { toast(it) })
            }
        }
        SnackbarHost(snack, Modifier.align(Alignment.BottomCenter).navigationBarsPadding().padding(12.dp))
    }
}

fun statusText(ctx: Context, r: SyncResult): String = when {
    r.error != null -> r.error
    r.onPhone == null -> "No Anyscan app found on this phone"
    r.onPhone == 0 -> "Connected via ${r.source} · no recordings saved in Anyscan yet"
    else -> "Connected via ${r.source} · ${r.onPhone} recording${if (r.onPhone != 1) "s" else ""} in Anyscan, all copied"
}

fun importUris(ctx: Context, uris: List<Uri>): Pair<Int, String?> {
    var n = 0
    var err: String? = null
    for (u in uris) {
        try {
            if (Library.get(ctx).importUri(ctx, u) != null) n++
        } catch (e: Exception) {
            err = e.message
        }
    }
    return n to err
}

fun shareFiles(ctx: Context, files: List<File>, mime: String, subject: String) {
    val uris = files.map { FileProvider.getUriForFile(ctx, "${ctx.packageName}.files", it) }
    val i = if (uris.size == 1) Intent(Intent.ACTION_SEND).putExtra(Intent.EXTRA_STREAM, uris[0])
    else Intent(Intent.ACTION_SEND_MULTIPLE).putParcelableArrayListExtra(Intent.EXTRA_STREAM, ArrayList(uris))
    i.type = mime
    i.putExtra(Intent.EXTRA_SUBJECT, subject)
    i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
    ctx.startActivity(Intent.createChooser(i, "Share").addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
}

fun shareDir(ctx: Context): File = File(ctx.cacheDir, "share/" + System.currentTimeMillis()).apply { mkdirs() }

fun exportFor(ctx: Context, e: Library.Entry, f: Format, chartItems: List<Int>? = null): File =
    Exports.export(e.rec, f, File(shareDir(ctx), Exports.defaultName(e.rec, f)), e.car, e.notes, chartItems)

// ---------------------------------------------------------------------------------------------
// Home

@OptIn(ExperimentalMaterial3Api::class, ExperimentalFoundationApi::class)
@Composable
fun HomeScreen(st: UiState, onOpen: (String) -> Unit, onSettings: () -> Unit, onSync: () -> Unit, onReports: () -> Unit, toast: (String) -> Unit) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var query by remember { mutableStateOf("") }
    var selected by remember { mutableStateOf(setOf<String>()) }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
        if (uris.isNotEmpty()) scope.launch {
            val (n, err) = withContext(Dispatchers.IO) { importUris(ctx, uris) }
            st.reload()
            toast(err ?: if (n > 0) "Imported $n recording${if (n > 1) "s" else ""}" else "Already in the library")
        }
    }
    BackHandler(enabled = selected.isNotEmpty()) { selected = emptySet() }
    val shown = st.entries.filter { e ->
        val q = query.trim().lowercase()
        q.isEmpty() || q.split(" ").all { w -> listOf(e.rec.name, e.car, e.notes, e.rec.items.joinToString(" ") { it.name }).joinToString(" ").lowercase().contains(w) }
    }
    Scaffold(topBar = {
        if (selected.isEmpty()) TopAppBar(title = { Text("AnyScan CSV") }, actions = {
            if (st.syncing) CircularProgressIndicator(Modifier.size(22.dp).padding(2.dp), strokeWidth = 2.dp)
            else IconButton(onClick = onSync) { Icon(Icons.Default.Refresh, "Copy new recordings now") }
            IconButton(onClick = { picker.launch(arrayOf("text/*", "application/octet-stream", "*/*")) }) { Icon(Icons.Default.Add, "Import CSV files") }
            IconButton(onClick = onReports) { Icon(Icons.AutoMirrored.Filled.List, "Anyscan reports") }
            IconButton(onClick = onSettings) { Icon(Icons.Default.Settings, "Settings") }
        })
        else TopAppBar(title = { Text("${selected.size} picked") }, navigationIcon = {
            IconButton(onClick = { selected = emptySet() }) { Icon(Icons.Default.Close, "Cancel") }
        }, actions = {
            IconButton(onClick = {
                val es = st.entries.filter { it.file.name in selected }
                scope.launch {
                    val f = withContext(Dispatchers.IO) {
                        Exports.zip(es.map { Triple(it.rec, it.car, it.notes) }, File(shareDir(ctx), "AnyScan recordings.zip"))
                    }
                    shareFiles(ctx, listOf(f), Format.ZIP.mime, "AnyScan recordings")
                }
            }) { Icon(Icons.Default.Share, "Share as ZIP") }
            IconButton(onClick = {
                val names = selected.toList()
                names.forEach { st.lib.remove(it) }
                selected = emptySet()
                st.reload()
                toast("Removed ${names.size} (kept in the app's removed folder)")
            }) { Icon(Icons.Default.Delete, "Remove") }
        })
    }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize()) {
            StatusCard(st, onSettings)
            OutlinedTextField(query, { query = it }, Modifier.fillMaxWidth().padding(horizontal = 12.dp, vertical = 4.dp),
                placeholder = { Text("Search name, car, item, note") }, leadingIcon = { Icon(Icons.Default.Search, null) }, singleLine = true)
            if (shown.isEmpty()) {
                Column(Modifier.fillMaxSize().padding(32.dp), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.Center) {
                    Text(if (st.entries.isEmpty()) "No recordings yet" else "Nothing matches", style = MaterialTheme.typography.titleLarge)
                    Spacer(Modifier.height(8.dp))
                    Text(if (st.entries.isEmpty()) "Save a recording in Anyscan (Live Data › tick items › Custom › Data recording › Save › OK). " +
                        "With Shizuku or root set up, it shows up here by itself. Or import CSV files with +, or share them to this app." else "",
                        style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            } else {
                LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = 80.dp)) {
                    var lastDay: LocalDate? = null
                    for (e in shown) {
                        val day = e.rec.start?.toLocalDate()
                        if (day != lastDay) {
                            lastDay = day
                            item(key = "h$day") {
                                Text(dayLabel(day), Modifier.padding(start = 16.dp, top = 14.dp, bottom = 4.dp), style = MaterialTheme.typography.labelLarge,
                                    color = MaterialTheme.colorScheme.primary)
                            }
                        }
                        item(key = e.file.name) {
                            val isSel = e.file.name in selected
                            ListItem(
                                headlineContent = { Text(e.car.ifEmpty { e.rec.name }, maxLines = 1, overflow = TextOverflow.Ellipsis) },
                                supportingContent = {
                                    val time = e.rec.start?.format(DateTimeFormatter.ofPattern("HH:mm")) ?: "?"
                                    Text((if (e.car.isNotEmpty()) e.rec.name + "\n" else "") + "$time · ${fmtDuration(e.rec.activeS)} · ${e.rec.items.size} item${if (e.rec.items.size != 1) "s" else ""}" +
                                        if (e.notes.isNotEmpty()) " · ${e.notes}" else "", maxLines = 3)
                                },
                                trailingContent = { if (isSel) Icon(Icons.Default.CheckCircle, "picked", tint = MaterialTheme.colorScheme.primary) },
                                colors = ListItemDefaults.colors(containerColor = if (isSel) MaterialTheme.colorScheme.secondaryContainer else MaterialTheme.colorScheme.surface),
                                modifier = Modifier.combinedClickable(
                                    onClick = { if (selected.isEmpty()) onOpen(e.file.name) else selected = if (isSel) selected - e.file.name else selected + e.file.name },
                                    onLongClick = { selected = if (isSel) selected - e.file.name else selected + e.file.name },
                                ),
                            )
                        }
                    }
                }
            }
        }
    }
}

fun dayLabel(d: LocalDate?): String = when (d) {
    null -> "Unknown date"
    LocalDate.now() -> "Today"
    LocalDate.now().minusDays(1) -> "Yesterday"
    else -> d.format(DateTimeFormatter.ofPattern("EEEE d MMMM yyyy"))
}

@Composable
fun StatusCard(st: UiState, onSettings: () -> Unit) {
    val ctx = LocalContext.current
    val settings = remember { Settings(ctx) }
    val access = settings.access
    val shizuku = if (access == "shizuku") ShizukuSource.state(ctx.packageManager) else null
    val needsSetup = access == "none" || (shizuku != null && shizuku != AccessState.READY) || st.lastResult?.error != null
    Card(Modifier.fillMaxWidth().padding(12.dp, 4.dp), colors = CardDefaults.cardColors(
        containerColor = if (needsSetup) MaterialTheme.colorScheme.tertiaryContainer else MaterialTheme.colorScheme.surfaceVariant)) {
        Row(Modifier.padding(12.dp), verticalAlignment = Alignment.CenterVertically) {
            Icon(if (needsSetup) Icons.Default.Warning else Icons.Default.CheckCircle, null)
            Spacer(Modifier.width(10.dp))
            val text = when {
                access == "none" -> "Automatic copy is off. Set up Shizuku or root to copy recordings from Anyscan by themselves."
                shizuku == AccessState.NOT_INSTALLED -> "Shizuku isn't installed. It lets this app read Anyscan's folder without root."
                shizuku == AccessState.NOT_RUNNING -> "Shizuku isn't running. Open Shizuku and start it."
                shizuku == AccessState.NO_PERMISSION -> "Allow this app in Shizuku to copy recordings."
                st.status.isNotEmpty() -> st.status
                else -> "Checking Anyscan's folder…"
            }
            Text(text, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
            if (needsSetup) FilledTonalButton(onClick = onSettings) { Text("Set up") }
        }
    }
}

// ---------------------------------------------------------------------------------------------
// Detail

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DetailScreen(st: UiState, e: Library.Entry, onBack: () -> Unit, toast: (String) -> Unit) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var tab by remember { mutableIntStateOf(0) }
    var chartSel by remember(e.file.name) { mutableStateOf(e.rec.items.indices.toSet()) }
    var shareMenu by remember { mutableStateOf(false) }
    var saveMenu by remember { mutableStateOf(false) }
    Scaffold(topBar = {
        TopAppBar(title = { Text(e.car.ifEmpty { e.rec.name }, maxLines = 1, overflow = TextOverflow.Ellipsis) },
            navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, "Back") } },
            actions = {
                Box {
                    IconButton(onClick = { shareMenu = true }) { Icon(Icons.Default.Share, "Share") }
                    DropdownMenu(shareMenu, { shareMenu = false }) {
                        Text("Share as", Modifier.padding(16.dp, 8.dp), style = MaterialTheme.typography.labelLarge)
                        for (f in Format.entries) DropdownMenuItem(text = { Text(f.label) }, onClick = {
                            shareMenu = false
                            scope.launch {
                                val out = withContext(Dispatchers.IO) { exportFor(ctx, e, f, chartSel.sorted()) }
                                shareFiles(ctx, listOf(out), f.mime, "AnyScan recording " + e.rec.name)
                            }
                        })
                        HorizontalDivider()
                        DropdownMenuItem(text = { Text("Summary as text (chat)") }, onClick = {
                            shareMenu = false
                            val i = Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, Exports.summary(e.rec, e.car, e.notes))
                            ctx.startActivity(Intent.createChooser(i, "Share"))
                        })
                    }
                }
                Box {
                    IconButton(onClick = { saveMenu = true }) { Icon(Icons.Default.MoreVert, "More") }
                    DropdownMenu(saveMenu, { saveMenu = false }) {
                        Text("Save to Download/AnyScan", Modifier.padding(16.dp, 8.dp), style = MaterialTheme.typography.labelLarge)
                        for (f in listOf(Format.PDF, Format.ORIGINAL, Format.CLEAN, Format.XLSX, Format.SUMMARY, Format.PNG)) DropdownMenuItem(text = { Text(f.label) }, onClick = {
                            saveMenu = false
                            scope.launch {
                                val r = withContext(Dispatchers.IO) {
                                    runCatching { Sync.copyToDownloads(ctx, e.file, f) }
                                }
                                toast(r.fold({ "Saved: $it" }, { "Not saved: ${it.message}" }))
                            }
                        })
                        HorizontalDivider()
                        DropdownMenuItem(text = { Text("Open in another app") }, onClick = {
                            saveMenu = false
                            scope.launch {
                                val out = withContext(Dispatchers.IO) { exportFor(ctx, e, Format.XLSX) }
                                val uri = FileProvider.getUriForFile(ctx, "${ctx.packageName}.files", out)
                                val i = Intent(Intent.ACTION_VIEW).setDataAndType(uri, Format.XLSX.mime).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                                runCatching { ctx.startActivity(Intent.createChooser(i, "Open with")) }.onFailure { toast("No app can open Excel files") }
                            }
                        })
                        DropdownMenuItem(text = { Text("Remove from library") }, leadingIcon = { Icon(Icons.Default.Delete, null) }, onClick = {
                            saveMenu = false
                            st.lib.remove(e.file.name)
                            st.reload()
                            onBack()
                            toast("Removed ${e.rec.name}")
                        })
                    }
                }
            })
    }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize()) {
            PrimaryTabRow(selectedTabIndex = tab) {
                listOf("Overview", "Chart", "Data").forEachIndexed { i, t -> Tab(tab == i, { tab = i }, text = { Text(t) }) }
            }
            when (tab) {
                0 -> Overview(st, e, toast) { items -> chartSel = items; tab = 1 }
                1 -> ChartTab(e, chartSel) { chartSel = it }
                else -> DataTab(e)
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun Overview(st: UiState, e: Library.Entry, toast: (String) -> Unit, showOnChart: (Set<Int>) -> Unit) {
    val ctx = LocalContext.current
    val rec = e.rec
    val hs = remember(e.file.name, st.version) { hints(rec) }
    var car by remember(e.file.name) { mutableStateOf(e.car) }
    var notes by remember(e.file.name) { mutableStateOf(e.notes) }
    var carMenu by remember { mutableStateOf(false) }
    val lineColor = MaterialTheme.colorScheme.primary.toArgb()
    LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(16.dp)) {
        item {
            Text(e.car.ifEmpty { rec.name }, style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.Bold)
            Text((if (e.car.isNotEmpty()) rec.name + " · " else "") + (rec.start?.format(DateTimeFormatter.ofPattern("EEEE d MMMM yyyy, HH:mm:ss")) ?: ""),
                color = MaterialTheme.colorScheme.onSurfaceVariant)
            Spacer(Modifier.height(12.dp))
        }
        item {
            Section("Recording") {
                val span = if (rec.start != null && rec.end != null) rec.start!!.format(DateTimeFormatter.ofPattern("HH:mm:ss")) + " – " + rec.end!!.format(DateTimeFormatter.ofPattern("HH:mm:ss")) else "-"
                Prop("Time", span)
                Prop("Length", fmtDuration(rec.activeS) + if (rec.pauses.isNotEmpty()) " of data (${fmtDuration(rec.spanS)} in all, ${rec.pauses.size} pause${if (rec.pauses.size > 1) "s" else ""})" else "")
                Prop("Samples", "${rec.samples} · ${"%.1f".format(rec.rateHz)} per second")
                Prop("Items", rec.items.size.toString())
                Prop("File", "${e.file.name} · ${fmtSize(e.file.length())}")
                if (e.info.optString("vin").isNotEmpty()) Prop("VIN", e.info.optString("vin") +
                    if (e.info.optString("car_source") == "vin-scan") " (from the Anyscan VIN scan in the same session)" else "")
                val src = e.info.optString("source")
                if (src.isNotEmpty()) Prop("Came from", when (src) {
                    "phone" -> "Anyscan's folder via ${e.info.optString("via")} · ${e.info.optString("pulled_at").replace('T', ' ')}"
                    else -> e.info.optString("original_path", "imported")
                })
            }
        }
        item {
            Section("Car and notes") {
                Box {
                    OutlinedTextField(car, { car = it }, Modifier.fillMaxWidth(), label = { Text("Car") }, singleLine = true,
                        trailingIcon = { IconButton(onClick = { carMenu = true }) { Icon(Icons.Default.ArrowDropDown, "Known cars") } })
                    DropdownMenu(carMenu, { carMenu = false }) {
                        for (c in st.lib.knownCars(Settings(ctx).defaultCar)) DropdownMenuItem(text = { Text(c) }, onClick = { car = c; carMenu = false })
                    }
                }
                Spacer(Modifier.height(8.dp))
                OutlinedTextField(notes, { notes = it }, Modifier.fillMaxWidth(), label = { Text("Notes") })
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                    TextButton(enabled = car != e.car || notes != e.notes, onClick = {
                        st.lib.setInfo(e.file.name, "car" to car.trim(), "notes" to notes.trim(), "car_source" to if (car.isNotBlank()) "user" else null)
                        if (car.isNotBlank()) st.lib.rememberCar(e.file.name, car.trim())
                        st.reload()
                        toast("Saved")
                    }) { Text("Save") }
                }
            }
        }
        if (hs.isNotEmpty()) item {
            Section("Hints", "Simple rules of thumb. A reading aid, not a diagnosis.") {
                for (h in hs) {
                    val (color, word) = when (h.level) {
                        Level.GOOD -> Color(0xFF0AAC23) to "OK"
                        Level.WATCH -> Color(0xFFFBB315) to "Watch"
                        Level.BAD -> Color(0xFFDC3C3D) to "Check"
                        Level.INFO -> MaterialTheme.colorScheme.outline to "Note"
                    }
                    Row(Modifier.fillMaxWidth().clip(MaterialTheme.shapes.small)
                        .combinedClickableSafe(enabled = h.items.isNotEmpty()) { showOnChart(h.items.toSet()) }
                        .padding(vertical = 8.dp), verticalAlignment = Alignment.Top) {
                        Box(Modifier.padding(top = 4.dp).size(10.dp).clip(CircleShape).background(color))
                        Spacer(Modifier.width(10.dp))
                        Column(Modifier.weight(1f)) {
                            Text("$word: ${h.title}", fontWeight = FontWeight.SemiBold)
                            Text(h.detail, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                    }
                }
            }
        }
        item {
            Section("Items", "Tap an item to see it on the chart.") {
                for (it in rec.items) {
                    val s = it.stats()
                    val d = s.decimals.coerceIn(0, 3)
                    val unit = if (it.unit.isNotEmpty()) " ${it.unit}" else ""
                    val sub = when {
                        s.n == 0 -> "text values: " + s.texts.joinToString(", ") { t -> "${t.first} ×${t.second}" }.ifEmpty { "none" }
                        s.constant -> "always ${fmtNum(s.min, d)}$unit"
                        else -> "min ${fmtNum(s.min, d)} · avg ${fmtNum(s.avg, maxOf(d, 1))} · max ${fmtNum(s.max, d)}$unit"
                    }
                    Row(Modifier.fillMaxWidth().clip(MaterialTheme.shapes.small).combinedClickableSafe(true) { showOnChart(setOf(it.index)) }
                        .padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text(it.name, fontWeight = FontWeight.Medium)
                            Text(sub, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        }
                        Canvas(Modifier.size(96.dp, 28.dp)) {
                            drawIntoCanvas { c ->
                                val n = c.nativeCanvas
                                n.save(); n.scale(density, density)
                                Chart.sparkline(n, size.width / density, size.height / density, rec, it.index, lineColor)
                                n.restore()
                            }
                        }
                    }
                }
            }
        }
        val idleRows = Analysis.phaseRows(rec, "idle")
        val raisedRows = Analysis.phaseRows(rec, "raised")
        if (idleRows.size >= 3 && raisedRows.size >= 3) item {
            Section("By engine phase", "Averages while idling vs above idle (found from RPM). Trims and O2 sensors often differ at idle.") {
                for (it in rec.items) {
                    val si = it.stats(idleRows); val sr = it.stats(raisedRows)
                    val unit = if (it.unit.isNotEmpty()) " ${it.unit}" else ""
                    val line = if (si.n > 0 || sr.n > 0) "idle ${if (si.n > 0) fmtNum(si.avg, 2) else "-"}   ·   above idle ${if (sr.n > 0) fmtNum(sr.avg, 2) else "-"}$unit"
                    else "idle: " + si.texts.joinToString(", ") { t -> "${t.first} ×${t.second}" } + "   ·   above: " + sr.texts.joinToString(", ") { t -> "${t.first} ×${t.second}" }
                    Column(Modifier.padding(vertical = 4.dp)) {
                        Text(it.name, fontWeight = FontWeight.Medium)
                        Text(line, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
            }
        }
        val prev = st.lib.previousOf(e)
        if (prev != null) item {
            val byName = prev.rec.items.associateBy { it.name.lowercase() }
            val rows = rec.items.mapNotNull { it2 ->
                val o = byName[it2.name.lowercase()] ?: return@mapNotNull null
                val a = o.stats(); val b = it2.stats()
                if (a.n == 0 || b.n == 0) null else Triple(it2, a.avg, b.avg)
            }
            if (rows.isNotEmpty()) Section("Compared with the previous recording of this car",
                "${prev.rec.name}" + (prev.rec.start?.let { ", " + it.format(DateTimeFormatter.ofPattern("d MMM yyyy HH:mm")) } ?: "") + ": average then → now") {
                for ((it2, a, b) in rows) Column(Modifier.padding(vertical = 4.dp)) {
                    Text(it2.name, fontWeight = FontWeight.Medium)
                    Text("${fmtNum(a, 2)} → ${fmtNum(b, 2)}${if (it2.unit.isNotEmpty()) " ${it2.unit}" else ""}   change ${String.format(java.util.Locale.US, "%+.2f", b - a)}",
                        style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }
        if (rec.warnings.isNotEmpty()) item { Section("About this file") { rec.warnings.forEach { w -> Text(w, style = MaterialTheme.typography.bodySmall) } } }
    }
}

@OptIn(ExperimentalFoundationApi::class)
fun Modifier.combinedClickableSafe(enabled: Boolean, onClick: () -> Unit): Modifier =
    if (enabled) this.combinedClickable(onClick = onClick) else this

@Composable
fun Section(title: String, subtitle: String? = null, content: @Composable ColumnScope.() -> Unit) {
    Text(title, style = MaterialTheme.typography.titleMedium, modifier = Modifier.padding(top = 8.dp))
    if (subtitle != null) Text(subtitle, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
    Card(Modifier.fillMaxWidth().padding(vertical = 8.dp)) { Column(Modifier.padding(12.dp), content = content) }
}

@Composable
fun Prop(k: String, v: String) {
    Column(Modifier.padding(vertical = 4.dp)) {
        Text(k, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
        Text(v)
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun ChartTab(e: Library.Entry, sel: Set<Int>, onSel: (Set<Int>) -> Unit) {
    val rec = e.rec
    var hoverX by remember { mutableStateOf<Float?>(null) }
    val dark = isSystemInDarkTheme()
    val items = sel.sorted()
    val heightDp = Chart.neededHeight(items.size)
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState())) {
        FlowRow(Modifier.padding(12.dp, 8.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            FilterChip(selected = sel.size == rec.items.size, onClick = { onSel(rec.items.indices.toSet()) }, label = { Text("All") })
            for (it in rec.items) FilterChip(selected = it.index in sel, onClick = {
                onSel(if (it.index in sel) sel - it.index else sel + it.index)
            }, label = { Text(it.name, maxLines = 1, overflow = TextOverflow.Ellipsis) })
        }
        Card(Modifier.fillMaxWidth().padding(horizontal = 8.dp)) {
            val density = LocalDensity.current.density
            Canvas(Modifier.fillMaxWidth().height(heightDp.dp)
                .pointerInput(rec) {
                    detectTapGestures(onTap = { o -> hoverX = o.x / density })
                }
                .pointerInput(rec) {
                    detectDragGestures(onDragEnd = {}, onDrag = { change, _ -> hoverX = change.position.x / density })
                }) {
                drawIntoCanvas { c ->
                    val n = c.nativeCanvas
                    n.save(); n.scale(density, density)
                    Chart.draw(n, size.width / density, size.height / density, rec, items, if (dark) Chart.DARK else Chart.LIGHT, hoverX)
                    n.restore()
                }
            }
        }
        Text("Touch or drag on the chart to read every item at that moment. Dashed lines mark pauses (cut out of the time axis).",
            Modifier.padding(12.dp), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}

@Composable
fun DataTab(e: Library.Entry) {
    val rec = e.rec
    val el = rec.elapsed
    val widths = listOf(124.dp, 64.dp) + rec.items.map { (it.label.length * 7).coerceIn(80, 220).dp }
    val total = widths.fold(0.dp) { a, b -> a + b }
    val mono = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace, fontSize = 12.sp)
    Box(Modifier.fillMaxSize().horizontalScroll(rememberScrollState())) {
        Column(Modifier.width(total)) {
            Row(Modifier.background(MaterialTheme.colorScheme.surfaceVariant).padding(vertical = 6.dp)) {
                (listOf("Time", "+s") + rec.items.map { it.label }).forEachIndexed { i, h ->
                    Text(h, Modifier.width(widths[i]).padding(horizontal = 6.dp), style = MaterialTheme.typography.labelSmall, maxLines = 2)
                }
            }
            LazyColumn {
                items(rec.samples) { r ->
                    Row(Modifier.padding(vertical = 2.dp)) {
                        val ms = rec.timesMs[r]
                        Text(Recording.toLocal(ms).format(DateTimeFormatter.ofPattern("HH:mm:ss")) + ".%03d".format(ms % 1000),
                            Modifier.width(widths[0]).padding(horizontal = 6.dp), style = mono, maxLines = 1, softWrap = false)
                        Text("%.2f".format(el[r]), Modifier.width(widths[1]).padding(horizontal = 6.dp), style = mono, maxLines = 1, softWrap = false)
                        rec.items.forEachIndexed { i, it ->
                            Text(it.raw[r].ifEmpty { "–" }, Modifier.width(widths[i + 2]).padding(horizontal = 6.dp), style = mono, maxLines = 1, softWrap = false)
                        }
                    }
                }
            }
        }
    }
}

// ---------------------------------------------------------------------------------------------
// Settings

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun SettingsScreen(onBack: () -> Unit, toast: (String) -> Unit) {
    val ctx = LocalContext.current
    val s = remember { Settings(ctx) }
    val scope = rememberCoroutineScope()
    var access by remember { mutableStateOf(s.access) }
    var tick by remember { mutableIntStateOf(0) }
    var background by remember { mutableStateOf(s.background) }
    var notify by remember { mutableStateOf(s.notify) }
    var copy by remember { mutableStateOf(s.copyToDownloads) }
    var fmt by remember { mutableStateOf(s.downloadsFormat) }
    var car by remember { mutableStateOf(s.defaultCar) }
    var rootOk by remember { mutableStateOf<Boolean?>(null) }
    DisposableEffect(Unit) {
        val l = Shizuku.OnRequestPermissionResultListener { _, _ -> tick++ }
        val b = Shizuku.OnBinderReceivedListener { tick++ }
        Shizuku.addRequestPermissionResultListener(l)
        Shizuku.addBinderReceivedListenerSticky(b)
        onDispose { Shizuku.removeRequestPermissionResultListener(l); Shizuku.removeBinderReceivedListener(b) }
    }
    LaunchedEffect(Unit) { while (true) { delay(2000); tick++ } }
    Scaffold(topBar = {
        TopAppBar(title = { Text("Settings") }, navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, "Back") } })
    }) { pad ->
        Column(Modifier.padding(pad).fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp)) {
            Section("Reading Anyscan's folder", "Android hides Android/data/com.xtooltech.* from other apps. Pick a way in; it only ever reads that folder.") {
                for ((key, title, sub) in listOf(
                    Triple("shizuku", "Shizuku (recommended, no root)", "Free app that gives adb-level access. Start it once after each reboot."),
                    Triple("root", "Root", "For rooted phones (Magisk etc.). Asks for root once."),
                    Triple("none", "Off", "Import files by hand (+) or share them to this app."),
                )) {
                    Row(Modifier.fillMaxWidth().selectable(access == key) {
                        access = key; s.access = key; Sync.schedule(ctx)
                    }.padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                        RadioButton(access == key, null)
                        Spacer(Modifier.width(8.dp))
                        Column { Text(title); Text(sub, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant) }
                    }
                }
                HorizontalDivider(Modifier.padding(vertical = 8.dp))
                key(tick) {
                    when (access) {
                        "shizuku" -> {
                            val state = ShizukuSource.state(ctx.packageManager)
                            Text("Shizuku: " + when (state) {
                                AccessState.READY -> "ready"
                                AccessState.NOT_INSTALLED -> "not installed"
                                AccessState.NOT_RUNNING -> "installed, not running"
                                AccessState.NO_PERMISSION -> "running, this app not allowed yet"
                                else -> state.name
                            }, fontWeight = FontWeight.SemiBold)
                            when (state) {
                                AccessState.NOT_INSTALLED -> {
                                    Text("1. Install Shizuku (Play Store or GitHub).\n2. Open it and start it with Wireless debugging (Shizuku shows the steps).\n3. Come back here and allow this app.",
                                        style = MaterialTheme.typography.bodySmall)
                                    Row {
                                        TextButton(onClick = { openUrl(ctx, "market://details?id=moe.shizuku.privileged.api") }) { Text("Play Store") }
                                        TextButton(onClick = { openUrl(ctx, "https://github.com/RikkaApps/Shizuku/releases") }) { Text("GitHub") }
                                    }
                                }
                                AccessState.NOT_RUNNING -> {
                                    Text("Open Shizuku and tap Start (via Wireless debugging, or via a computer with adb). It has to be started again after a reboot.",
                                        style = MaterialTheme.typography.bodySmall)
                                    TextButton(onClick = {
                                        ctx.packageManager.getLaunchIntentForPackage("moe.shizuku.privileged.api")?.let { ctx.startActivity(it) }
                                    }) { Text("Open Shizuku") }
                                }
                                AccessState.NO_PERMISSION -> Button(onClick = { Shizuku.requestPermission(1) }) { Text("Allow in Shizuku") }
                                else -> {}
                            }
                        }
                        "root" -> {
                            Text("Root: " + when (rootOk) { null -> "not checked"; true -> "granted"; false -> "not available or refused" }, fontWeight = FontWeight.SemiBold)
                            Button(onClick = { scope.launch { rootOk = withContext(Dispatchers.IO) { RootSource.available() } } }) { Text("Check root") }
                        }
                        else -> {}
                    }
                }
            }
            Section("When a recording is copied") {
                SwitchRow("Check in the background", "About every 15 minutes, and every 15 s while the app is open", background) {
                    background = it; s.background = it; Sync.schedule(ctx)
                }
                SwitchRow("Notify me", null, notify) { notify = it; s.notify = it }
                SwitchRow("Also put a copy in Download/AnyScan", "So file managers and other apps see it", copy) { copy = it; s.copyToDownloads = it }
                if (copy) FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    for ((f, short) in listOf(Format.ORIGINAL to "Original", Format.CLEAN to "Readable CSV", Format.XLSX to "Excel"))
                        FilterChip(fmt == f.name, { fmt = f.name; s.downloadsFormat = f.name }, label = { Text(short) })
                }
                OutlinedTextField(car, { car = it; s.defaultCar = it.trim() }, Modifier.fillMaxWidth().padding(top = 8.dp),
                    label = { Text("Car for new recordings (empty = none)") }, singleLine = true, keyboardOptions = KeyboardOptions.Default)
            }
            Section("About") {
                Text("AnyScan CSV ${BuildConfig.VERSION_NAME}")
                Text("Copies, lists, charts, exports and shares the live-data recordings XTOOL Anyscan+ saves. Not affiliated with XTOOL.",
                    style = MaterialTheme.typography.bodySmall)
                TextButton(onClick = { openUrl(ctx, "https://github.com/LELL0/anyscan-csv") }) { Text("github.com/LELL0/anyscan-csv") }
            }
        }
    }
}

@Composable
fun SwitchRow(title: String, sub: String?, value: Boolean, onChange: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth().padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text(title)
            if (sub != null) Text(sub, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        Switch(value, onChange)
    }
}

fun openUrl(ctx: Context, url: String) {
    runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)) }
}


@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ReportsScreen(st: UiState, onBack: () -> Unit) {
    val ctx = LocalContext.current
    val reports = remember(st.version) { st.lib.reports() }
    Scaffold(topBar = {
        TopAppBar(title = { Text("Anyscan reports") }, navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, "Back") } })
    }) { pad ->
        if (reports.isEmpty()) {
            Column(Modifier.padding(pad).fillMaxSize().padding(32.dp), verticalArrangement = Arrangement.Center, horizontalAlignment = Alignment.CenterHorizontally) {
                Text("No reports yet", style = MaterialTheme.typography.titleLarge)
                Text("PDF reports you save in Anyscan are copied here with the recordings (Shizuku or root needed).",
                    style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        } else LazyColumn(Modifier.padding(pad).fillMaxSize()) {
            items(reports) { r ->
                ListItem(
                    headlineContent = { Text(r.car, maxLines = 2, overflow = TextOverflow.Ellipsis) },
                    supportingContent = { Text(listOfNotNull(r.time?.format(DateTimeFormatter.ofPattern("d MMM yyyy HH:mm")), r.vin.ifEmpty { null }, fmtSize(r.file.length())).joinToString(" · ")) },
                    trailingContent = {
                        IconButton(onClick = { shareFiles(ctx, listOf(r.file), "application/pdf", r.car) }) { Icon(Icons.Default.Share, "Share") }
                    },
                    modifier = Modifier.combinedClickableSafe(true) {
                        val uri = FileProvider.getUriForFile(ctx, "${ctx.packageName}.files", r.file)
                        runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW).setDataAndType(uri, "application/pdf").addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)) }
                    },
                )
            }
        }
    }
}
