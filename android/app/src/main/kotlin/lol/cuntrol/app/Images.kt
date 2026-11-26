package lol.cuntrol.app

import android.content.ContentProvider
import android.content.ContentValues
import android.content.Context
import android.database.Cursor
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.os.ParcelFileDescriptor
import lol.cuntrol.core.sha
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileNotFoundException

/**
 * Card pictures on the phone: fetched with the app's session, shrunk to at most
 * 1440 px and stored encrypted with the cache's data key. The notification shade
 * reads them through [ImageProvider]; nothing is left unencrypted on disk.
 */
object Images {
    private const val MAX_SIDE = 1440
    private val NAME = Regex("[0-9a-f]{32}")

    private fun dir(context: Context) = File(context.noBackupFilesDir, "images").apply { mkdirs() }
    fun name(url: String): String = sha(url)
    private fun file(context: Context, name: String) = File(dir(context), "$name.bin")

    fun has(context: Context, url: String) = file(context, name(url)).exists()

    /** The shade and bubbles read pictures through this address. */
    fun uri(context: Context, url: String): Uri = Uri.parse("content://${context.packageName}.images/${name(url)}.jpg")

    /** Decrypted JPEG bytes by file name, for the provider. */
    fun read(context: Context, name: String): ByteArray? {
        if (!NAME.matches(name)) return null
        val f = file(context, name)
        if (!f.exists()) return null
        return runCatching { Repo.db.dataSealer().open(f.readBytes()) }.getOrNull()
    }

    /** Shrink, encrypt and keep a picture under [url]. */
    fun store(context: Context, url: String, bitmap: Bitmap) {
        val scale = MAX_SIDE.toFloat() / maxOf(bitmap.width, bitmap.height)
        val small = if (scale < 1f) Bitmap.createScaledBitmap(bitmap, (bitmap.width * scale).toInt().coerceAtLeast(1),
            (bitmap.height * scale).toInt().coerceAtLeast(1), true) else bitmap
        val jpeg = ByteArrayOutputStream().also { small.compress(Bitmap.CompressFormat.JPEG, 85, it) }.toByteArray()
        val target = file(context, name(url))
        val tmp = File(target.parentFile, target.name + ".part")
        tmp.writeBytes(Repo.db.dataSealer().seal(jpeg))
        if (!tmp.renameTo(target)) { target.delete(); tmp.renameTo(target) }
    }

    private fun decode(bytes: ByteArray): Bitmap? {
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
        if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return null
        var sample = 1
        while (maxOf(bounds.outWidth, bounds.outHeight) / (sample * 2) >= MAX_SIDE) sample *= 2
        return BitmapFactory.decodeByteArray(bytes, 0, bytes.size, BitmapFactory.Options().apply { inSampleSize = sample })
    }

    /** Fetch what is missing (background thread). True when the picture is on the phone afterwards. */
    fun ensure(context: Context, url: String): Boolean {
        if (has(context, url)) return true
        val bytes = Repo.client.image(url) ?: return false
        val bitmap = decode(bytes) ?: return false
        return runCatching { store(context, url, bitmap); true }.getOrDefault(false)
    }

    /** For the app's own screens (background thread): from the phone, or fetched now. */
    fun load(context: Context, url: String): Bitmap? {
        if (!ensure(context, url)) return null
        return read(context, name(url))?.let(::decode)
    }

    /** Drop pictures no card refers to any more. */
    fun prune(context: Context, keepUrls: Collection<String>) {
        val keep = keepUrls.map(::name).toSet()
        dir(context).listFiles()?.forEach { f -> if (f.name.removeSuffix(".bin").removeSuffix(".part") !in keep) f.delete() }
    }

    fun clear(context: Context) { dir(context).listFiles()?.forEach { it.delete() } }
}

/**
 * Read-only pictures for the system UI (notifications, bubbles). Not exported: the
 * system gets a per-notification read grant. Each read decrypts into a temporary
 * file that is unlinked at once, so only the open descriptor holds the plain JPEG.
 */
class ImageProvider : ContentProvider() {
    override fun onCreate() = true
    override fun getType(uri: Uri) = "image/jpeg"

    override fun openFile(uri: Uri, mode: String): ParcelFileDescriptor {
        if (mode != "r") throw SecurityException("read only")
        val ctx = context ?: throw FileNotFoundException()
        val name = uri.lastPathSegment?.removeSuffix(".jpg") ?: throw FileNotFoundException()
        val data = Images.read(ctx, name) ?: throw FileNotFoundException(name)
        val tmp = File.createTempFile("img", ".jpg", ctx.cacheDir)
        try {
            tmp.writeBytes(data)
            return ParcelFileDescriptor.open(tmp, ParcelFileDescriptor.MODE_READ_ONLY)
        } finally {
            tmp.delete()
        }
    }

    override fun query(uri: Uri, projection: Array<out String>?, selection: String?, selectionArgs: Array<out String>?, sortOrder: String?): Cursor? = null
    override fun insert(uri: Uri, values: ContentValues?): Uri? = null
    override fun delete(uri: Uri, selection: String?, selectionArgs: Array<out String>?) = 0
    override fun update(uri: Uri, values: ContentValues?, selection: String?, selectionArgs: Array<out String>?) = 0
}
