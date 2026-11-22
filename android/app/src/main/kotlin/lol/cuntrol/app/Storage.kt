package lol.cuntrol.app

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import lol.cuntrol.core.Op
import lol.cuntrol.core.OpState
import lol.cuntrol.core.OutboxStore
import lol.cuntrol.core.ServerConfig
import lol.cuntrol.core.SessionStore
import org.json.JSONObject
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * AES-256-GCM with a key that never leaves the Android Keystore. Every cached card,
 * queued answer and token is stored encrypted with it. The key needs no user
 * authentication, because the background sync must read and write while locked.
 */
object Box {
    private const val ALIAS = "cuntrol-data-v1"

    private fun key(): SecretKey {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (ks.getKey(ALIAS, null) as? SecretKey)?.let { return it }
        val gen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        gen.init(KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256)
            .build())
        return gen.generateKey()
    }

    @Synchronized fun seal(plain: ByteArray): ByteArray {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key())
        val iv = cipher.iv
        return byteArrayOf(iv.size.toByte()) + iv + cipher.doFinal(plain)
    }

    @Synchronized fun open(sealed: ByteArray): ByteArray {
        val n = sealed[0].toInt()
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, sealed, 1, n))
        return cipher.doFinal(sealed, 1 + n, sealed.size - 1 - n)
    }

    fun sealText(text: String): ByteArray = seal(text.toByteArray(Charsets.UTF_8))
    fun openText(sealed: ByteArray): String = String(open(sealed), Charsets.UTF_8)
}

class Db(context: Context) : SQLiteOpenHelper(context, "cuntrol.db", null, 1) {
    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL("CREATE TABLE kv(k TEXT PRIMARY KEY, v BLOB NOT NULL)")
        // The state column is plain so a drain can claim with one UPDATE … WHERE state IN (…).
        db.execSQL("CREATE TABLE outbox(op_id TEXT PRIMARY KEY, state TEXT NOT NULL, created INTEGER NOT NULL, data BLOB NOT NULL)")
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) = Unit

    fun put(key: String, value: String?) {
        if (value == null) { writableDatabase.delete("kv", "k=?", arrayOf(key)); return }
        writableDatabase.insertWithOnConflict("kv", null, ContentValues().apply {
            put("k", key); put("v", Box.sealText(value))
        }, SQLiteDatabase.CONFLICT_REPLACE)
    }

    fun get(key: String): String? = readableDatabase.rawQuery("SELECT v FROM kv WHERE k=?", arrayOf(key)).use { c ->
        if (c.moveToFirst()) runCatching { Box.openText(c.getBlob(0)) }.getOrNull() else null
    }

    fun clearAll() {
        writableDatabase.delete("kv", null, null)
        writableDatabase.delete("outbox", null, null)
    }
}

/** The outbox on disk. Claims are one transaction, so the UI and the worker never both send an op. */
class SqlOutboxStore(private val db: Db) : OutboxStore {
    private fun read(blob: ByteArray): Op = Op.fromJson(JSONObject(Box.openText(blob)))

    private fun values(op: Op) = ContentValues().apply {
        put("op_id", op.opId); put("state", op.state.name); put("created", op.createdAt)
        put("data", Box.sealText(op.toJson().toString()))
    }

    override fun all(): List<Op> = db.readableDatabase.rawQuery("SELECT data FROM outbox ORDER BY created", null).use { c ->
        buildList { while (c.moveToNext()) runCatching { add(read(c.getBlob(0))) } }
    }

    override fun get(opId: String): Op? =
        db.readableDatabase.rawQuery("SELECT data FROM outbox WHERE op_id=?", arrayOf(opId)).use { c ->
            if (c.moveToFirst()) read(c.getBlob(0)) else null
        }

    override fun insert(op: Op) {
        db.writableDatabase.insertOrThrow("outbox", null, values(op))
    }

    override fun update(op: Op) {
        db.writableDatabase.update("outbox", values(op), "op_id=?", arrayOf(op.opId))
    }

    override fun transition(opId: String, from: Set<OpState>, to: OpState, at: Long): Op? {
        val w = db.writableDatabase
        w.beginTransaction()
        try {
            val op = get(opId) ?: return null
            if (op.state !in from) return null
            val next = op.copy(state = to, updatedAt = at)
            w.update("outbox", values(next), "op_id=? AND state=?", arrayOf(opId, op.state.name))
            w.setTransactionSuccessful()
            return next
        } finally {
            w.endTransaction()
        }
    }

    override fun delete(opId: String, ifIn: Set<OpState>): Boolean {
        if (ifIn.isEmpty()) return false
        val marks = ifIn.joinToString(",") { "?" }
        return db.writableDatabase.delete("outbox", "op_id=? AND state IN ($marks)",
            arrayOf(opId) + ifIn.map { it.name }) > 0
    }
}

/** Session cookie, CSRF and tunnel credentials, encrypted in the same database. */
class Settings(private val db: Db) : SessionStore {
    override var session: String?
        get() = db.get("session")
        set(value) = db.put("session", value)
    override var csrf: String?
        get() = db.get("csrf")
        set(value) = db.put("csrf", value)

    var baseUrl: String
        get() = db.get("base_url") ?: DEFAULT_URL
        set(value) = db.put("base_url", value.trim().trimEnd('/'))
    var accessClientId: String?
        get() = db.get("cf_id")
        set(value) = db.put("cf_id", value?.trim()?.ifEmpty { null })
    var accessClientSecret: String?
        get() = db.get("cf_secret")
        set(value) = db.put("cf_secret", value?.trim()?.ifEmpty { null })
    var pushEndpoint: String?
        get() = db.get("push_endpoint")
        set(value) = db.put("push_endpoint", value)
    var pushRegistered: String?
        get() = db.get("push_registered")
        set(value) = db.put("push_registered", value)
    var theme: String
        get() = db.get("theme") ?: "system"
        set(value) = db.put("theme", value)

    fun server(): ServerConfig = ServerConfig(baseUrl, ServerConfig.originOf(baseUrl), accessClientId, accessClientSecret)

    companion object {
        const val DEFAULT_URL = "https://cuntrol.lol"
    }
}
