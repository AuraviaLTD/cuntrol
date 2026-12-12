package lol.cuntrol.app

import android.content.ActivityNotFoundException
import android.content.ContentProvider
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.database.Cursor
import android.database.MatrixCursor
import android.net.Uri
import android.os.ParcelFileDescriptor
import android.provider.OpenableColumns
import android.webkit.MimeTypeMap
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import lol.cuntrol.core.CardFile
import lol.cuntrol.core.sha
import java.io.File
import java.io.FileNotFoundException

/**
 * Files on cards (PDFs, videos, pictures at full size): fetched once with the app's session,
 * kept encrypted like the pictures and opened in the phone's own viewer through [FilesProvider].
 */
object Files {
    private val NAME = Regex("[0-9a-f]{32}")

    private fun dir(context: Context) = File(context.noBackupFilesDir, "files").apply { mkdirs() }
    private fun stored(context: Context, url: String) = File(dir(context), sha(url) + ".bin")

    /** A file name a viewer can show; its extension tells the provider the type. */
    private fun safe(name: String) = name.replace(Regex("[^\\w.+-]+"), "-").trim('-', '.').ifEmpty { "datei" }.take(100)

    fun uri(context: Context, f: CardFile): Uri = Uri.parse("content://${context.packageName}.files/${sha(f.url)}/${Uri.encode(safe(f.name))}")

    fun has(context: Context, f: CardFile): Boolean = stored(context, f.url).exists()

    /** Fetch [f] once and keep it encrypted. False when the cockpit cannot serve it now. */
    fun ensure(context: Context, f: CardFile): Boolean {
        val target = stored(context, f.url)
        if (target.exists()) return true
        val bytes = Repo.client.file(f.url) ?: return false
        return runCatching {
            val tmp = File(target.parentFile, target.name + ".part")
            tmp.writeBytes(Repo.db.dataSealer().seal(bytes))
            if (!tmp.renameTo(target)) { target.delete(); tmp.renameTo(target) }
            true
        }.getOrDefault(false)
    }

    /** The first frame of a stored video, for the card before it plays. */
    fun poster(context: Context, f: CardFile): android.graphics.Bitmap? = if (!has(context, f)) null else runCatching {
        val r = android.media.MediaMetadataRetriever()
        try {
            r.setDataSource(context, uri(context, f))
            r.getFrameAtTime(0, android.media.MediaMetadataRetriever.OPTION_CLOSEST_SYNC)
        } finally {
            r.release()
        }
    }.getOrNull()

    /** Fetch (if needed) and open [f] in a viewer. Returns a message when it did not open. */
    suspend fun open(context: Context, f: CardFile): String? {
        val ready = withContext(Dispatchers.IO) { ensure(context, f) }
        if (!ready) return "${f.kind} gerade nicht erreichbar. Bitte gleich noch einmal."
        val view = Intent(Intent.ACTION_VIEW).setDataAndType(uri(context, f), f.mime)
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
        return try {
            context.startActivity(Intent.createChooser(view, "${f.kind} öffnen").addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            null
        } catch (e: ActivityNotFoundException) {
            "Keine App auf dem Handy öffnet ${f.kind}-Dateien."
        }
    }

    /** Decrypted bytes by stored name, for the provider. */
    fun read(context: Context, name: String): ByteArray? {
        if (!NAME.matches(name)) return null
        val f = File(dir(context), "$name.bin")
        if (!f.exists()) return null
        return runCatching { Repo.db.dataSealer().open(f.readBytes()) }.getOrNull()
    }

    /** Drop files no card refers to any more. */
    fun prune(context: Context, keepUrls: Collection<String>) {
        val keep = keepUrls.map(::sha).toSet()
        dir(context).listFiles()?.forEach { f -> if (f.name.removeSuffix(".part").removeSuffix(".bin") !in keep) f.delete() }
    }

    fun clear(context: Context) { dir(context).listFiles()?.forEach { it.delete() } }
}

/**
 * Read-only card files for viewer apps. Not exported: a viewer gets a one-time read grant.
 * Each read decrypts into a temporary file that is unlinked at once.
 */
class FilesProvider : ContentProvider() {
    override fun onCreate() = true

    private fun parts(uri: Uri): Pair<String, String> {
        val segments = uri.pathSegments
        if (segments.size != 2) throw FileNotFoundException()
        return segments[0] to segments[1]
    }

    override fun getType(uri: Uri): String {
        val name = uri.lastPathSegment ?: return "application/octet-stream"
        return MimeTypeMap.getSingleton().getMimeTypeFromExtension(name.substringAfterLast('.', "").lowercase()) ?: "application/octet-stream"
    }

    override fun openFile(uri: Uri, mode: String): ParcelFileDescriptor {
        if (mode != "r") throw SecurityException("read only")
        val ctx = context ?: throw FileNotFoundException()
        val (key, name) = parts(uri)
        val data = Files.read(ctx, key) ?: throw FileNotFoundException(name)
        val tmp = File.createTempFile("file", "." + name.substringAfterLast('.', "bin"), ctx.cacheDir)
        try {
            tmp.writeBytes(data)
            return ParcelFileDescriptor.open(tmp, ParcelFileDescriptor.MODE_READ_ONLY)
        } finally {
            tmp.delete()
        }
    }

    override fun query(uri: Uri, projection: Array<out String>?, selection: String?, selectionArgs: Array<out String>?, sortOrder: String?): Cursor {
        val (key, name) = parts(uri)
        val cols = projection ?: arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE)
        val size = context?.let { Files.read(it, key)?.size?.toLong() } ?: 0L
        return MatrixCursor(cols).apply {
            addRow(cols.map { when (it) { OpenableColumns.DISPLAY_NAME -> name; OpenableColumns.SIZE -> size; else -> null } })
        }
    }

    override fun insert(uri: Uri, values: ContentValues?): Uri? = null
    override fun delete(uri: Uri, selection: String?, selectionArgs: Array<out String>?) = 0
    override fun update(uri: Uri, values: ContentValues?, selection: String?, selectionArgs: Array<out String>?) = 0
}
