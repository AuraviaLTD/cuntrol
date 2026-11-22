package lol.cuntrol.core

import org.json.JSONArray
import org.json.JSONObject

// Small helpers over org.json. Android ships the same API, so the core runs
// unchanged on the phone and in plain JVM tests.

fun JSONObject.str(key: String): String? =
    if (has(key) && !isNull(key)) opt(key)?.toString() else null

fun JSONObject.text(key: String): String = str(key) ?: ""

fun JSONObject.bool(key: String): Boolean? =
    if (has(key) && !isNull(key)) (opt(key) as? Boolean) else null

fun JSONObject.int(key: String): Int? =
    if (has(key) && !isNull(key)) (opt(key) as? Number)?.toInt() else null

fun JSONObject.double(key: String): Double? =
    if (has(key) && !isNull(key)) (opt(key) as? Number)?.toDouble() else null

fun JSONObject.obj(key: String): JSONObject? = optJSONObject(key)

fun JSONObject.arr(key: String): JSONArray = optJSONArray(key) ?: JSONArray()

fun JSONArray.objects(): List<JSONObject> = (0 until length()).mapNotNull { optJSONObject(it) }

fun JSONArray.strings(): List<String> = (0 until length()).mapNotNull { i ->
    if (isNull(i)) null else opt(i)?.toString()
}

fun stringsToJson(values: Collection<String>): JSONArray = JSONArray().also { a -> values.forEach { a.put(it) } }
