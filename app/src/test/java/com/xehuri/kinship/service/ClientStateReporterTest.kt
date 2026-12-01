package com.xehuri.kinship.service

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import com.google.common.truth.Truth.assertThat
import com.xehuri.kinship.config.ServerConfig
import org.json.JSONArray
import org.json.JSONObject
import org.junit.After
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.util.concurrent.CopyOnWriteArrayList

/**
 * [ClientStateReporter] 契约测试：`POST /api/clients/state` 的请求体结构与上报节奏。
 *
 * 覆盖点（对应 `docs/dev/api-sources-status.md`「手机（Android）」节）：
 * 1. 13 个数据源的顺序 / 名称 / 分组与后端目录一致；
 * 2. `enabled` 精确映射生产 accessor，默认值与契约一致（battery/upload/cache 默认开）；
 * 3. `settings` 8 键、`rules` 中文标签条目、各数据源 `config` 键名；
 * 4. 隐私：请求体不含 token / 密码 / server_url / 数据库路径原文；
 * 5. 上报节奏：无 token 不发、内容不变且未满 5 分钟不发、满 5 分钟重发、内容变化立即发、
 *    失败不抛异常且按 5 分钟节奏退避（不每轮重试）。
 *
 * 注入假传输层与假时钟（[ClientStateReporter.transport] / `clock` / `dispatcher`），
 * 不联网、不引入新依赖。
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class ClientStateReporterTest {

    private lateinit var context: Context

    /** 假传输层记录的一次请求（body 为契约请求体原文） */
    private data class Sent(val url: String, val token: String, val body: String)

    private val sent = CopyOnWriteArrayList<Sent>()
    private var transportResult = true
    private var now = 1_796_000_000_000L

    @Before
    fun setUp() {
        context = ApplicationProvider.getApplicationContext()
        clearPrefs()
        // 设备名：client_id 取 ServerConfig.effectiveDeviceName，client_name 取 getDeviceName
        context.getSharedPreferences(PREFS_APP, Context.MODE_PRIVATE)
            .edit().putString("device_name", DEVICE_NAME).commit()
        ServerConfig.init(context)

        sent.clear()
        transportResult = true
        now = 1_796_000_000_000L

        ClientStateReporter.resetForTests()
        ClientStateReporter.transport = object : ClientStateReporter.Transport {
            override fun post(context: Context, url: String, token: String, body: String): Boolean {
                sent.add(Sent(url, token, body))
                return transportResult
            }
        }
        ClientStateReporter.clock = { now }
        // 同步执行器：不用真线程，报告返回时即可断言请求体
        ClientStateReporter.dispatcher = { it.run() }
    }

    @After
    fun tearDown() {
        ClientStateReporter.resetForTests()
        clearPrefs()
    }

    // ========================================================================
    // 1. 数据源目录：顺序 / 名称 / 分组
    // ========================================================================

    @Test
    fun `sources follow the contract catalog order`() {
        val snapshot = snapshot()
        val sources = snapshot.getJSONArray("sources")
        assertThat(sources.length()).isEqualTo(13)

        val expected = listOf(
            Triple("foreground", "前台应用", "系统状态"),
            Triple("notification", "通知", "采集与上传"),
            Triple("health", "健康与手环", "采集与上传"),
            Triple("audio", "环境音频", "采集与上传"),
            Triple("wake_word", "语音唤醒", "采集与上传"),
            Triple("gps", "位置", "采集与上传"),
            Triple("wifi", "WiFi/网络", "系统状态"),
            Triple("bluetooth", "蓝牙", "系统状态"),
            Triple("screen_state", "屏幕状态", "系统状态"),
            Triple("input_content", "输入内容", "采集与上传"),
            Triple("battery", "电量与充电", "采集与上传"),
            Triple("upload", "感知数据上传", "采集与上传"),
            Triple("cache", "离线缓存", "采集与上传")
        )
        expected.forEachIndexed { index, (id, name, group) ->
            val item = sources.getJSONObject(index)
            assertThat(item.getString("id")).isEqualTo(id)
            assertThat(item.getString("name")).isEqualTo(name)
            assertThat(item.getString("group")).isEqualTo(group)
        }
    }

    // ========================================================================
    // 2. enabled 映射与默认值
    // ========================================================================

    @Test
    fun `enabled maps to production toggles`() {
        DataCollectorService.setForegroundEnabled(context, true)
        DataCollectorService.setNotificationEnabled(context, true)
        DataCollectorService.setHealthEnabled(context, false)
        DataCollectorService.setAudioEnabled(context, true)
        DataCollectorService.setLocalKwsEnabled(context, false)
        DataCollectorService.setGpsEnabled(context, true)
        DataCollectorService.setWifiEnabled(context, true)
        DataCollectorService.setBluetoothEnabled(context, false)
        DataCollectorService.setScreenStateEnabled(context, true)
        DataCollectorService.setInputContentEnabled(context, true)
        DataCollectorService.setBatteryEnabled(context, false)
        DataCollectorService.setUploadEnabled(context, true)
        DataCollectorService.setCacheEnabled(context, false)

        val snapshot = snapshot(serviceRunning = true)
        assertEnabled(snapshot, "foreground", true)
        assertEnabled(snapshot, "notification", true)
        assertEnabled(snapshot, "health", false)
        assertEnabled(snapshot, "audio", true)
        assertEnabled(snapshot, "wake_word", false)
        assertEnabled(snapshot, "gps", true)
        assertEnabled(snapshot, "wifi", true)
        assertEnabled(snapshot, "bluetooth", false)
        assertEnabled(snapshot, "screen_state", true)
        assertEnabled(snapshot, "input_content", true)
        assertEnabled(snapshot, "battery", false)
        assertEnabled(snapshot, "upload", true)
        assertEnabled(snapshot, "cache", false)

        // running：开关打开且服务在跑才算真在跑；关掉的源一律 false
        assertThat(sourceById(snapshot, "foreground").getBoolean("running")).isTrue()
        assertThat(sourceById(snapshot, "health").getBoolean("running")).isFalse()
        // 无障碍权限未授予：input_content 开着也 running=false
        assertThat(sourceById(snapshot, "input_content").getBoolean("running")).isFalse()
    }

    @Test
    fun `defaults match the documented contract`() {
        val snapshot = snapshot(serviceRunning = true)
        // 默认关：10 项
        listOf(
            "foreground", "notification", "health", "audio", "wake_word",
            "gps", "wifi", "bluetooth", "screen_state", "input_content"
        ).forEach { assertEnabled(snapshot, it, false) }
        // 默认开：3 项
        listOf("battery", "upload", "cache").forEach { assertEnabled(snapshot, it, true) }

        val settings = snapshot.getJSONObject("settings")
        assertThat(settings.getLong("loop_ms")).isEqualTo(30_000L)
        assertThat(settings.getLong("notify_ms")).isEqualTo(5_000L)
        assertThat(settings.getLong("health_interval_ms")).isEqualTo(3_600_000L)
        assertThat(settings.getLong("gps_interval_ms")).isEqualTo(300_000L)
        assertThat(settings.getLong("system_state_interval_ms")).isEqualTo(1_000L)
        assertThat(settings.getInt("hint_tone_volume")).isEqualTo(90)
        assertThat(settings.getInt("tts_volume")).isEqualTo(100)
        assertThat(settings.getBoolean("widgets_enabled")).isTrue()
    }

    // ========================================================================
    // 3. settings / rules / 各数据源 config 键名
    // ========================================================================

    @Test
    fun `settings and client rules carry configured values`() {
        DataCollectorService.setLoopInterval(context, 60_000L)
        DataCollectorService.setNotifyInterval(context, 7_000L)
        DataCollectorService.setHealthIntervalMs(context, 1_800_000L)
        DataCollectorService.setGpsIntervalMs(context, 600_000L)
        DataCollectorService.setSystemStateIntervalMs(context, 2_000L)
        DataCollectorService.setHintToneVolume(context, 55)
        DataCollectorService.setTtsVolume(context, 66)
        DataCollectorService.setWidgetsEnabled(context, false)
        DataCollectorService.setHealthUploadMode(context, DataCollectorService.HEALTH_MODE_SCHEDULE)
        DataCollectorService.setHealthScheduleTimes(context, "08:00,22:00")

        val snapshot = snapshot()
        val settings = snapshot.getJSONObject("settings")
        assertThat(settings.getLong("loop_ms")).isEqualTo(60_000L)
        assertThat(settings.getLong("notify_ms")).isEqualTo(7_000L)
        assertThat(settings.getLong("health_interval_ms")).isEqualTo(1_800_000L)
        assertThat(settings.getLong("gps_interval_ms")).isEqualTo(600_000L)
        assertThat(settings.getLong("system_state_interval_ms")).isEqualTo(2_000L)
        assertThat(settings.getInt("hint_tone_volume")).isEqualTo(55)
        assertThat(settings.getInt("tts_volume")).isEqualTo(66)
        assertThat(settings.getBoolean("widgets_enabled")).isFalse()

        // 客户端级规则：中文标签条目，键名固定
        assertThat(ruleValue(snapshot, "upload_mode")).isEqualTo("定时时段")
        assertThat(ruleValue(snapshot, "health_schedule_times")).isEqualTo("08:00,22:00")
        assertThat(ruleValue(snapshot, "health_interval")).isEqualTo("30 分钟")
    }

    @Test
    fun `per source config keys follow the contract`() {
        DataCollectorService.setGpsIntervalMs(context, 600_000L)
        DataCollectorService.setGpsAccuracyPriority(context, DataCollectorService.GPS_PRIORITY_HIGH)
        DataCollectorService.setGpsMinDisplacementM(context, 25L)
        DataCollectorService.setGpsMaxAccuracyM(context, 50L)
        DataCollectorService.setGpsFixTimeoutMs(context, 15_000L)
        DataCollectorService.setGpsReverseGeocode(context, true)
        DataCollectorService.setAudioSegmentMs(context, 30_000L)
        DataCollectorService.setAudioUploadBatchMs(context, 120_000L)
        DataCollectorService.setUploadFormat(context, "flac")
        DataCollectorService.setKwsKeywords(context, "小爱同学")
        DataCollectorService.setKwsScore(context, 2.0f)
        DataCollectorService.setKwsThreshold(context, 0.3f)
        DataCollectorService.setKwsIntervalMs(context, 200)
        DataCollectorService.setNotifyUploadEnabled(context, true)
        DataCollectorService.setNotifySensitiveApps(context, "com.a.one,com.b.two")

        val snapshot = snapshot()

        val gps = sourceById(snapshot, "gps").getJSONObject("config")
        assertThat(gps.getLong("interval_ms")).isEqualTo(600_000L)
        assertThat(gps.getString("accuracy_priority")).isEqualTo(DataCollectorService.GPS_PRIORITY_HIGH)
        assertThat(gps.getLong("min_displacement_m")).isEqualTo(25L)
        assertThat(gps.getLong("max_accuracy_m")).isEqualTo(50L)
        assertThat(gps.getLong("fix_timeout_ms")).isEqualTo(15_000L)
        assertThat(gps.getBoolean("reverse_geocode")).isTrue()

        val audio = sourceById(snapshot, "audio").getJSONObject("config")
        assertThat(audio.getLong("segment_ms")).isEqualTo(30_000L)
        assertThat(audio.getLong("upload_batch_ms")).isEqualTo(120_000L)
        assertThat(audio.getString("format")).isEqualTo("flac")

        val wake = sourceById(snapshot, "wake_word").getJSONObject("config")
        assertThat(wake.getBoolean("local_kws")).isFalse()
        assertThat(wake.getString("keywords")).isEqualTo("小爱同学")
        assertThat(wake.getDouble("score")).isEqualTo(2.0)
        assertThat(wake.getDouble("threshold")).isEqualTo(0.3f.toDouble())
        assertThat(wake.getInt("interval_ms")).isEqualTo(200)

        val notify = sourceById(snapshot, "notification").getJSONObject("config")
        assertThat(notify.getBoolean("upload_enabled")).isTrue()
        assertThat(notify.getJSONArray("sensitive_apps").length()).isEqualTo(2)
        assertThat(notify.getLong("notify_ms")).isEqualTo(5_000L)

        val input = sourceById(snapshot, "input_content").getJSONObject("config")
        assertThat(input.getBoolean("accessibility_available")).isFalse()

        // 数据库路径：只给布尔；未配置 = false
        val health = sourceById(snapshot, "health").getJSONObject("config")
        assertThat(health.getBoolean("db_path_present")).isFalse()
        DataCollectorService.setDbPath(context, "/storage/emulated/0/private/gb.db")
        val after = snapshot()
        assertThat(sourceById(after, "health").getJSONObject("config").getBoolean("db_path_present"))
            .isTrue()
        assertThat(after.toString()).doesNotContain("/storage/emulated/0/private/gb.db")
    }

    // ========================================================================
    // 4. 隐私：绝不出现 token / 密码 / 服务器地址 / 路径原文
    // ========================================================================

    @Test
    fun `snapshot never leaks secrets or private content`() {
        val secretToken = "token-abc-123"
        val secretPassword = "hunter2-secret"
        val secretServerUrl = "https://secret-host.example:8443"
        context.getSharedPreferences(PREFS_APP, Context.MODE_PRIVATE).edit()
            .putString("auth_token", secretToken)
            .putString("server_url", secretServerUrl)
            .putString("auth_username", "alice")
            .putString("auth_password", secretPassword)
            .putBoolean("ssl_verify", false)
            .commit()
        DataCollectorService.setDbPath(context, "/storage/emulated/0/private/gb.db")
        DataCollectorService.setNotifySensitiveApps(context, "com.private.app")

        val snapshot = snapshot()
        val body = snapshot.toString()
        assertThat(body).doesNotContain(secretToken)
        assertThat(body).doesNotContain(secretPassword)
        assertThat(body).doesNotContain(secretServerUrl)
        assertThat(body).doesNotContain("/storage/emulated/0/private/gb.db")
        assertThat(body).doesNotContain("auth_token")
        assertThat(body).doesNotContain("server_url")
        assertThat(body).doesNotContain("password")
        // db_path_present 是唯一允许出现的“路径”相关键
        assertThat(allKeys(snapshot)).contains("db_path_present")
        val forbiddenKeyParts = listOf("token", "password", "secret", "clipboard", "input_text")
        allKeys(snapshot).forEach { key ->
            forbiddenKeyParts.forEach { bad ->
                assertThat(key.lowercase()).doesNotContain(bad)
            }
        }
    }

    // ========================================================================
    // 5. 上报节奏
    // ========================================================================

    @Test
    fun `no token skips sending`() {
        // setUp 已清空 prefs：没有 auth_token（未登录）
        assertThat(ClientStateReporter.reportIfNeeded(context, force = true)).isFalse()
        assertThat(sent).isEmpty()
    }

    @Test
    fun `unchanged snapshot is resent only after five minutes`() {
        setToken("tok-1")

        assertThat(ClientStateReporter.reportIfNeeded(context, force = true)).isTrue()
        assertThat(sent).hasSize(1)
        assertThat(sent[0].url).isEqualTo("http://localhost:8768/api/clients/state")
        assertThat(sent[0].token).isEqualTo("tok-1")

        val first = JSONObject(sent[0].body)
        assertThat(first.getInt("schema")).isEqualTo(1)
        assertThat(first.getString("client_type")).isEqualTo("phone")
        assertThat(first.getString("client_id")).isEqualTo(DEVICE_NAME)

        // 内容没变、距上次不足 5 分钟：不发
        now += ClientStateReporter.MIN_REPORT_INTERVAL_MS - 1
        assertThat(ClientStateReporter.reportIfNeeded(context)).isFalse()
        assertThat(sent).hasSize(1)

        // 到 5 分钟：重发（内容指纹不含 reported_at，两次内容一致）
        now += 1
        assertThat(ClientStateReporter.reportIfNeeded(context)).isTrue()
        assertThat(sent).hasSize(2)
        assertThat(stripReportedAt(sent[1].body)).isEqualTo(stripReportedAt(sent[0].body))
        // reported_at 随墙钟前进（ISO 8601 带偏移）
        assertThat(JSONObject(sent[1].body).getString("reported_at"))
            .isNotEqualTo(JSONObject(sent[0].body).getString("reported_at"))
    }

    @Test
    fun `changed snapshot is sent immediately`() {
        setToken("tok-1")
        assertThat(ClientStateReporter.reportIfNeeded(context, force = true)).isTrue()
        assertThat(sent).hasSize(1)

        // 打开位置采集：内容变化 → 不等 5 分钟立即上报
        DataCollectorService.setGpsEnabled(context, true)
        assertThat(ClientStateReporter.reportIfNeeded(context)).isTrue()
        assertThat(sent).hasSize(2)
        assertThat(sourceById(JSONObject(sent[1].body), "gps").getBoolean("enabled")).isTrue()
    }

    @Test
    fun `failed send backs off instead of retrying every loop`() {
        transportResult = false
        setToken("tok-1")

        assertThat(ClientStateReporter.reportIfNeeded(context, force = true)).isTrue()
        assertThat(sent).hasSize(1)

        // 失败后内容未变：按 5 分钟节奏退避，不在下一轮（30 秒）立即重试
        now += 1_000L
        assertThat(ClientStateReporter.reportIfNeeded(context)).isFalse()
        assertThat(sent).hasSize(1)

        // 内容一变仍立即重发
        DataCollectorService.setWifiEnabled(context, true)
        assertThat(ClientStateReporter.reportIfNeeded(context)).isTrue()
        assertThat(sent).hasSize(2)

        // 到点再试（仍失败也不抛异常、不落离线缓存）
        now += ClientStateReporter.MIN_REPORT_INTERVAL_MS
        assertThat(ClientStateReporter.reportIfNeeded(context)).isTrue()
        assertThat(sent).hasSize(3)
    }

    // ========================================================================
    // 6. 请求体元数据
    // ========================================================================

    @Test
    fun `snapshot metadata matches the contract`() {
        setToken("tok-1")
        val snapshot = snapshot()
        assertThat(snapshot.getInt("schema")).isEqualTo(1)
        assertThat(snapshot.getString("client_type")).isEqualTo("phone")
        assertThat(snapshot.getString("client_id")).isEqualTo(DEVICE_NAME)
        assertThat(snapshot.getString("client_name")).isEqualTo(DEVICE_NAME)
        assertThat(snapshot.getString("platform")).startsWith("android ")
        // app_version 允许为空串（未开启 buildConfig，取已安装包 versionName），但必须是字符串且 ≤64 字符
        assertThat(snapshot.get("app_version") is String).isTrue()
        assertThat(snapshot.getString("app_version").length).isAtMost(64)
        assertThat(snapshot.getString("reported_at"))
            .matches("\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}[+-]\\d{2}:\\d{2}")

        assertThat(ClientStateReporter.reportIfNeeded(context, force = true)).isTrue()
        assertThat(sent[0].body.toByteArray(Charsets.UTF_8).size).isLessThan(64 * 1024)
    }

    // ========================================================================
    // 工具方法
    // ========================================================================

    private fun snapshot(serviceRunning: Boolean = true): JSONObject =
        ClientStateReporter.buildSnapshot(context, serviceRunning = serviceRunning)

    private fun setToken(token: String) {
        context.getSharedPreferences(PREFS_APP, Context.MODE_PRIVATE).edit()
            .putString("auth_token", token).commit()
    }

    private fun clearPrefs() {
        listOf(PREFS_APP, "sensor_toggles", "data_collector").forEach { name ->
            context.getSharedPreferences(name, Context.MODE_PRIVATE).edit().clear().commit()
        }
    }

    private fun sourceById(snapshot: JSONObject, id: String): JSONObject {
        val sources = snapshot.getJSONArray("sources")
        for (i in 0 until sources.length()) {
            val item = sources.getJSONObject(i)
            if (item.getString("id") == id) return item
        }
        throw AssertionError("snapshot 缺少数据源: $id")
    }

    private fun assertEnabled(snapshot: JSONObject, id: String, expected: Boolean) {
        assertThat(sourceById(snapshot, id).getBoolean("enabled")).isEqualTo(expected)
    }

    private fun ruleValue(snapshot: JSONObject, key: String): String? {
        val rules = snapshot.optJSONArray("rules") ?: return null
        for (i in 0 until rules.length()) {
            val item = rules.getJSONObject(i)
            if (item.getString("key") == key) return item.getString("value")
        }
        return null
    }

    /** 去掉易变的 reported_at 后比对两次请求体 */
    private fun stripReportedAt(body: String): String =
        JSONObject(body).apply { remove("reported_at") }.toString()

    /** 递归收集所有 JSON 键名（隐私断言用） */
    private fun allKeys(value: Any?): List<String> = when (value) {
        is JSONObject -> value.keys().asSequence().flatMap { key ->
            sequenceOf(key) + allKeys(value.opt(key)).asSequence()
        }.toList()

        is JSONArray -> (0 until value.length()).flatMap { index ->
            allKeys(value.opt(index))
        }

        else -> emptyList()
    }

    private companion object {
        const val PREFS_APP = "axeuh_prefs"
        const val DEVICE_NAME = "测试手机"
    }
}
