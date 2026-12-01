package com.xehuri.kinship.service

import android.content.Context
import android.os.Build
import com.xehuri.kinship.config.ServerConfig
import com.xehuri.kinship.network.AppHttpClient
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import timber.log.Timber
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * 客户端采集状态上报器：把本机「采集开关 / 规则 / 配置」快照上报后端。
 *
 * 契约真源：`docs/dev/api-sources-status.md`（端点一 `POST /api/clients/state` 与
 * 「客户端上报内容 → 手机（Android）」节）。手机侧的开关、采集规则与配置只存在本地
 * `SharedPreferences`，服务端原本不可见；本对象按契约把 13 个数据源的开关、规则与配置
 * 数值周期上报，供 `GET /api/sources/status` 聚合与 AI 工具使用。
 *
 * ## 上报节奏（由 [DataCollectorService] 主循环驱动）
 * - 服务启动完成：强制上报一次（[reportIfNeeded] `force = true`）；
 * - 主循环每轮（`loop_ms`，默认 30 秒）：内容有变化立即上报，无变化至少每 5 分钟一次
 *   （[MIN_REPORT_INTERVAL_MS]）。
 *
 * 发送一律在独立后台线程（生产默认起线程），**失败只记 [Timber] 警告**：不落离线缓存、
 * 不阻塞主循环、不改变既有上传/心跳行为（状态快照是幂等快照，丢一轮无数据损失）。
 *
 * ## 隐私边界（硬约束）
 * 只上报开关、规则、配置数值与中文标签，**绝不读取或上报**：`auth_token`（仅作
 * `Authorization: Bearer` 头使用，不进请求体）、账号密码、`server_url`、通知正文、
 * 剪贴板内容、键盘输入内容、Gadgetbridge 数据库路径原文（只给 `db_path_present` 布尔）。
 *
 * ## 可测性
 * [transport] / [clock] / [dispatcher] 是三个注入缝：生产默认走 OkHttp + 系统时钟 + 独立线程；
 * 单测注入假传输层与假时钟即可断言请求体，不引入任何新依赖。快照构建（[buildSnapshot]）
 * 是纯函数：只读 SharedPreferences 与系统常量，不发网络、不写 prefs。
 */
object ClientStateReporter {

    /** 请求体契约版本（后端只接受 1） */
    const val SCHEMA_VERSION = 1

    /** 客户端类型：手机 */
    const val CLIENT_TYPE_PHONE = "phone"

    /** 上报端点（拼在 [ServerConfig.BASE_URL] 之后） */
    const val ENDPOINT_PATH = "/api/clients/state"

    /** 内容无变化时的最小上报间隔（毫秒）：契约要求「无变化至少每 5 分钟一次」 */
    const val MIN_REPORT_INTERVAL_MS = 300_000L

    /** 最近一次上报尝试的内容指纹（不含 `reported_at`），存 `data_collector` */
    const val KEY_LAST_JSON = "client_state_last_json"

    /** 最近一次上报尝试的墙钟毫秒，存 `data_collector`（失败也记，用于退避到 5 分钟） */
    const val KEY_LAST_TS = "client_state_last_ts"

    /** `data_collector` prefs 名（与服务侧访问器同源） */
    private const val PD = "data_collector"

    /** `axeuh_prefs` prefs 名（token / 设备名 / 服务器地址所在文件） */
    private const val PAP = "axeuh_prefs"

    /** 契约里 `sources[].name` 为 1..64 字符、`config` 序列化 ≤ 8 KiB/项，长文本统一截断 */
    private const val MAX_CONFIG_STRING = 800

    /** `sources[].rules[].value` 为 1..128 字符 */
    private const val MAX_RULE_VALUE = 128

    /** 规则键/标签上限（契约 1..128） */
    private const val MAX_RULE_KEY = 64

    /** 敏感应用名单最多上报条数（prefs 里是包名，逗号/换行/分号分隔） */
    private const val MAX_SENSITIVE_APPS = 50

    /** 单个 sensitive_apps 条目上限 */
    private const val MAX_SENSITIVE_APP_LEN = 64

    // 数据源分组（与后端目录 `services/source_catalog.py` 一致）
    private const val GROUP_SYSTEM = "系统状态"
    private const val GROUP_COLLECT = "采集与上传"

    /** 传输层注入缝：后台线程内调用，返回 true = 2xx 成功；实现方不得向外抛异常 */
    internal interface Transport {
        fun post(context: Context, url: String, token: String, body: String): Boolean
    }

    /** 生产传输层：OkHttp 同步 POST JSON，失败/异常一律返回 false 并记日志 */
    private object OkHttpTransport : Transport {
        /** 复用同一 OkHttp 客户端（AppHttpClient 的 SSL 策略变更会原地 rebuild） */
        @Volatile
        private var client: AppHttpClient? = null

        override fun post(context: Context, url: String, token: String, body: String): Boolean = try {
            val http = synchronized(this) {
                client ?: AppHttpClient(context.applicationContext ?: context).also { client = it }
            }
            val builder = Request.Builder()
                .url(url)
                .post(body.toRequestBody("application/json".toMediaType()))
            if (token.isNotEmpty()) builder.header("Authorization", "Bearer $token")
            http.getClient().newCall(builder.build()).execute().use { response ->
                if (response.isSuccessful) {
                    true
                } else {
                    Timber.w("客户端状态上报失败：HTTP ${response.code}（不落离线缓存）")
                    false
                }
            }
        } catch (e: Exception) {
            Timber.w("客户端状态上报失败：${e.message}（不落离线缓存）")
            false
        }
    }

    /** 默认发送调度器：独立后台线程执行，绝不占用主循环线程 */
    private val defaultDispatcher: (Runnable) -> Unit = { runnable ->
        try {
            Thread(runnable, "ClientStateReport").start()
        } catch (e: Exception) {
            Timber.w("客户端状态上报线程启动失败：${e.message}")
        }
    }

    /** 当前传输层实现（单测注入假实现） */
    internal var transport: Transport = OkHttpTransport

    /** 当前时钟（单测注入固定值，保证 `reported_at` 与 5 分钟节奏可断言） */
    internal var clock: () -> Long = { System.currentTimeMillis() }

    /** 当前发送调度器（单测注入同步执行器，便于立即断言请求体） */
    internal var dispatcher: (Runnable) -> Unit = defaultDispatcher

    /** 单飞标志：上一轮 HTTP 未结束时跳过本轮，避免慢网络堆积并发请求 */
    @Volatile
    private var inFlight = false

    /** 还原所有注入缝（单测 `@After` 调用，避免污染同 JVM 的其他测试类） */
    internal fun resetForTests() {
        transport = OkHttpTransport
        clock = { System.currentTimeMillis() }
        dispatcher = defaultDispatcher
        inFlight = false
    }

    // ========================================================================
    // 快照构建（纯函数：只读 prefs/系统常量，不发网络、不写 prefs）
    // ========================================================================

    /**
     * 构建契约请求体（含 `reported_at`，它是最后一个键——内容指纹会整键移除后比对）。
     *
     * @param context 任意 Context（内部取 applicationContext）
     * @param serviceRunning 采集服务是否在运行；缺省取 [DataCollectorService.running]
     */
    fun buildSnapshot(
        context: Context,
        serviceRunning: Boolean = DataCollectorService.running.value
    ): JSONObject {
        val ctx = context.applicationContext ?: context
        return JSONObject().apply {
            put("schema", SCHEMA_VERSION)
            put("client_type", CLIENT_TYPE_PHONE)
            // client_id = 设备名（改名视为新客户端，与契约一致）
            put("client_id", ServerConfig.effectiveDeviceName)
            put("client_name", DataCollectorService.getDeviceName(ctx))
            put("app_version", appVersion(ctx))
            put("platform", "android " + (Build.VERSION.RELEASE ?: ""))
            put("sources", buildSources(ctx, serviceRunning))
            put("settings", buildSettings(ctx))
            put("rules", buildRules(ctx))
            // reported_at 放最后：指纹比对 = 克隆后整键移除，顺序稳定
            put("reported_at", isoTime(clock()))
        }
    }

    /**
     * 内容指纹：请求体去掉 `reported_at` 后的字符串。
     *
     * `reported_at` 每轮都变，不能参与「内容是否变化」判定，否则每轮都会重发。
     */
    internal fun fingerprint(snapshot: JSONObject): String = try {
        JSONObject(snapshot.toString()).apply { remove("reported_at") }.toString()
    } catch (_: Exception) {
        snapshot.toString()
    }

    /** 13 个数据源，顺序与契约目录表完全一致 */
    private fun buildSources(ctx: Context, serviceRunning: Boolean): JSONArray {
        val arr = JSONArray()
        val systemInterval = DataCollectorService.getSystemStateIntervalMs(ctx)

        // 1 前台应用（UsageStats；与 wifi/蓝牙/屏幕共用 system_state_interval_ms）
        arr.put(
            source(
                id = "foreground", name = "前台应用", group = GROUP_SYSTEM,
                enabled = DataCollectorService.isForegroundEnabled(ctx),
                running = serviceRunning,
                config = JSONObject().put("interval_ms", systemInterval)
            )
        )

        // 2 通知（采集开关 notification_enabled；上行开关 notify_upload_enabled 在 config）
        val notifyUpload = DataCollectorService.isNotifyUploadEnabled(ctx)
        val sensitiveAppList = sensitiveApps(ctx)
        arr.put(
            source(
                id = "notification", name = "通知", group = GROUP_COLLECT,
                enabled = DataCollectorService.isNotificationEnabled(ctx),
                running = serviceRunning,
                config = JSONObject().apply {
                    put("upload_enabled", notifyUpload)
                    put("sensitive_apps", sensitiveAppList)
                    put("notify_ms", DataCollectorService.getNotifyInterval(ctx))
                },
                rules = JSONArray().apply {
                    put(rule("upload_enabled", "通知上传", onOff(notifyUpload)))
                    put(rule("sensitive_apps", "敏感应用", "${sensitiveAppList.length()} 个"))
                }
            )
        )

        // 3 健康与手环（db_path_present 只给布尔，绝不报路径原文）
        val healthMode = DataCollectorService.getHealthUploadMode(ctx)
        val scheduleTimes = DataCollectorService.getHealthScheduleTimes(ctx)
        val dbPathPresent = DataCollectorService.hasCustomDbPath(ctx)
        arr.put(
            source(
                id = "health", name = "健康与手环", group = GROUP_COLLECT,
                enabled = DataCollectorService.isHealthEnabled(ctx),
                running = serviceRunning,
                config = JSONObject().apply {
                    put("upload_mode", healthMode)
                    put("interval_ms", DataCollectorService.getHealthIntervalMs(ctx))
                    put("schedule_times", scheduleTimes)
                    put("db_path_present", dbPathPresent)
                },
                rules = JSONArray().apply {
                    put(rule("upload_mode", "上传模式", healthModeText(healthMode)))
                    put(rule("interval", "采集间隔", durationText(DataCollectorService.getHealthIntervalMs(ctx))))
                    put(rule("schedule_times", "定时时段", scheduleTimes.ifBlank { "未设置" }))
                    put(rule("db_source", "数据库来源", if (dbPathPresent) "自定义" else "默认路径"))
                }
            )
        )

        // 4 环境音频（分段 / 批量上传间隔 / 上传格式）
        val audioFormat = DataCollectorService.getUploadFormat(ctx)
        val segmentMs = DataCollectorService.getAudioSegmentMs(ctx)
        val batchMs = DataCollectorService.getAudioUploadBatchMs(ctx)
        arr.put(
            source(
                id = "audio", name = "环境音频", group = GROUP_COLLECT,
                enabled = DataCollectorService.isAudioEnabled(ctx),
                running = serviceRunning,
                config = JSONObject().apply {
                    put("segment_ms", segmentMs)
                    put("upload_batch_ms", batchMs)
                    put("format", audioFormat)
                },
                rules = JSONArray().apply {
                    put(rule("segment", "分段时长", durationText(segmentMs)))
                    put(rule("batch", "上传间隔", durationText(batchMs)))
                    put(rule("format", "上传格式", if (audioFormat == "flac") "无损 FLAC" else "原始 WAV"))
                }
            )
        )

        // 5 语音唤醒（端侧 KWS；keywords 为空串表示沿用 assets 内置词表）
        val kwsEnabled = DataCollectorService.isLocalKwsEnabled(ctx)
        val keywords = DataCollectorService.getKwsKeywords(ctx).take(MAX_CONFIG_STRING)
        val kwsScore = DataCollectorService.getKwsScore(ctx)
        val kwsThreshold = DataCollectorService.getKwsThreshold(ctx)
        arr.put(
            source(
                id = "wake_word", name = "语音唤醒", group = GROUP_COLLECT,
                enabled = kwsEnabled,
                running = serviceRunning,
                config = JSONObject().apply {
                    put("local_kws", kwsEnabled)
                    put("keywords", keywords)
                    put("score", kwsScore.toDouble())
                    put("threshold", kwsThreshold.toDouble())
                    put("interval_ms", DataCollectorService.getKwsIntervalMs(ctx))
                },
                rules = JSONArray().apply {
                    put(rule("keywords", "唤醒词", keywords.ifBlank { "内置词表" }))
                    put(rule("score", "灵敏度", kwsScore.toString()))
                    put(rule("threshold", "判定阈值", kwsThreshold.toString()))
                }
            )
        )

        // 6 位置 GPS（间隔 + 5 项行为开关）
        val gpsInterval = DataCollectorService.getGpsIntervalMs(ctx)
        val gpsPriority = DataCollectorService.getGpsAccuracyPriority(ctx)
        arr.put(
            source(
                id = "gps", name = "位置", group = GROUP_COLLECT,
                enabled = DataCollectorService.isGpsEnabled(ctx),
                running = serviceRunning,
                config = JSONObject().apply {
                    put("interval_ms", gpsInterval)
                    put("accuracy_priority", gpsPriority)
                    put("min_displacement_m", DataCollectorService.getGpsMinDisplacementM(ctx))
                    put("max_accuracy_m", DataCollectorService.getGpsMaxAccuracyM(ctx))
                    put("fix_timeout_ms", DataCollectorService.getGpsFixTimeoutMs(ctx))
                    put("reverse_geocode", DataCollectorService.isGpsReverseGeocode(ctx))
                },
                rules = JSONArray().apply {
                    put(rule("interval", "采集间隔", durationText(gpsInterval)))
                    put(rule("accuracy", "精度优先级", gpsPriorityText(gpsPriority)))
                    put(rule("reverse_geocode", "逆地理编码", onOff(DataCollectorService.isGpsReverseGeocode(ctx))))
                }
            )
        )

        // 7 WiFi/网络
        arr.put(
            source(
                id = "wifi", name = "WiFi/网络", group = GROUP_SYSTEM,
                enabled = DataCollectorService.isWifiEnabled(ctx),
                running = serviceRunning,
                config = JSONObject().put("interval_ms", systemInterval)
            )
        )

        // 8 蓝牙
        arr.put(
            source(
                id = "bluetooth", name = "蓝牙", group = GROUP_SYSTEM,
                enabled = DataCollectorService.isBluetoothEnabled(ctx),
                running = serviceRunning,
                config = JSONObject().put("interval_ms", systemInterval)
            )
        )

        // 9 屏幕状态
        arr.put(
            source(
                id = "screen_state", name = "屏幕状态", group = GROUP_SYSTEM,
                enabled = DataCollectorService.isScreenStateEnabled(ctx),
                running = serviceRunning,
                config = JSONObject().put("interval_ms", systemInterval)
            )
        )

        // 10 输入内容（无障碍能力是否可用；running 需权限就绪才算真在跑）
        val accessibility = accessibilityAvailable(ctx)
        arr.put(
            source(
                id = "input_content", name = "输入内容", group = GROUP_COLLECT,
                enabled = DataCollectorService.isInputContentEnabled(ctx),
                running = serviceRunning && accessibility,
                config = JSONObject().put("accessibility_available", accessibility),
                rules = JSONArray().apply {
                    put(rule("accessibility", "无障碍权限", if (accessibility) "可用" else "未授权"))
                }
            )
        )

        // 11 电量与充电（默认开，无额外配置）
        arr.put(
            source(
                id = "battery", name = "电量与充电", group = GROUP_COLLECT,
                enabled = DataCollectorService.isBatteryEnabled(ctx),
                running = serviceRunning
            )
        )

        // 12 感知数据上传（默认开）
        arr.put(
            source(
                id = "upload", name = "感知数据上传", group = GROUP_COLLECT,
                enabled = DataCollectorService.isUploadEnabled(ctx),
                running = serviceRunning
            )
        )

        // 13 离线缓存（默认开）
        arr.put(
            source(
                id = "cache", name = "离线缓存", group = GROUP_COLLECT,
                enabled = DataCollectorService.isCacheEnabled(ctx),
                running = serviceRunning
            )
        )

        return arr
    }

    /** 客户端级配置（契约 `settings` 的 8 个键） */
    private fun buildSettings(ctx: Context): JSONObject = JSONObject().apply {
        put("loop_ms", DataCollectorService.getLoopInterval(ctx))
        put("notify_ms", DataCollectorService.getNotifyInterval(ctx))
        put("health_interval_ms", DataCollectorService.getHealthIntervalMs(ctx))
        put("gps_interval_ms", DataCollectorService.getGpsIntervalMs(ctx))
        put("system_state_interval_ms", DataCollectorService.getSystemStateIntervalMs(ctx))
        put("hint_tone_volume", DataCollectorService.getHintToneVolume(ctx))
        put("tts_volume", DataCollectorService.getTtsVolume(ctx))
        put("widgets_enabled", DataCollectorService.isWidgetsEnabled(ctx))
    }

    /** 客户端级规则（中文标签化的健康调度 / 上传模式条目） */
    private fun buildRules(ctx: Context): JSONArray {
        val healthMode = DataCollectorService.getHealthUploadMode(ctx)
        val scheduleTimes = DataCollectorService.getHealthScheduleTimes(ctx)
        return JSONArray().apply {
            put(rule("upload_mode", "上传模式", healthModeText(healthMode)))
            put(rule("health_interval", "健康采集间隔", durationText(DataCollectorService.getHealthIntervalMs(ctx))))
            put(rule("health_schedule_times", "健康定时时段", scheduleTimes.ifBlank { "未设置" }))
        }
    }

    // ========================================================================
    // 上报主流程
    // ========================================================================

    /**
     * 按需上报一次（主循环/启动时调用，**立即返回、绝不阻塞调用线程**）。
     *
     * 发送条件（任一满足即发）：
     * - [force] 为 true（服务启动强制上报一次）；
     * - 本次快照与上次上报尝试的内容不同（[fingerprint] 不含 `reported_at`）；
     * - 距上次上报尝试 ≥ [MIN_REPORT_INTERVAL_MS]（5 分钟）。
     *
     * 无 token（未登录）直接跳过，不发起任何网络请求。
     *
     * @return true = 已交给后台线程发送；false = 本轮未发送（无 token / 内容未变且未到点 / 上一轮仍在飞）
     */
    fun reportIfNeeded(context: Context, force: Boolean = false): Boolean {
        val ctx = context.applicationContext ?: context
        return try {
            val token = authToken(ctx)
            if (token.isEmpty()) return false
            val snapshot = buildSnapshot(ctx)
            val current = fingerprint(snapshot)
            val prefs = ctx.getSharedPreferences(PD, Context.MODE_PRIVATE)
            val lastJson = prefs.getString(KEY_LAST_JSON, null)
            val lastTs = prefs.getLong(KEY_LAST_TS, 0L)
            val due = force || current != lastJson || clock() - lastTs >= MIN_REPORT_INTERVAL_MS
            if (!due) return false
            // 单飞：上一轮 HTTP 还没结束就不再堆叠（慢网络下不放大并发）
            if (!compareAndSetInFlight(false, true)) return false

            val url = ServerConfig.BASE_URL.trimEnd('/') + ENDPOINT_PATH
            val body = snapshot.toString()
            dispatchSend(ctx, prefs, url, token, body, current)
            true
        } catch (e: Exception) {
            Timber.w("客户端状态快照构建失败：${e.message}")
            inFlight = false
            false
        }
    }

    /** 后台线程发送 + 记账：失败也落内容指纹与时间戳（避免每轮重试风暴；内容一变仍立即重发） */
    private fun dispatchSend(
        ctx: Context,
        prefs: android.content.SharedPreferences,
        url: String,
        token: String,
        body: String,
        contentFingerprint: String
    ) {
        try {
            dispatcher(
                Runnable {
                    var ok = false
                    try {
                        ok = transport.post(ctx, url, token, body)
                    } catch (e: Exception) {
                        Timber.w("客户端状态上报异常：${e.message}")
                    } finally {
                        try {
                            // 成功/失败都记账：失败后无变化的内容按 5 分钟节奏重试，不每轮（30 秒）重发
                            prefs.edit()
                                .putString(KEY_LAST_JSON, contentFingerprint)
                                .putLong(KEY_LAST_TS, clock())
                                .apply()
                        } catch (e: Exception) {
                            Timber.w("客户端状态上报记账失败：${e.message}")
                        }
                        if (!ok) Timber.w("客户端状态快照未送达（不落离线缓存，下轮按 5 分钟节奏重试）")
                        inFlight = false
                    }
                }
            )
        } catch (e: Exception) {
            // 调度器本身失败（例如线程创建失败）：释放单飞标志，下一轮继续
            Timber.w("客户端状态上报调度失败：${e.message}")
            inFlight = false
        }
    }

    /** 单飞标志置位（Robolectric/单线程下无需原子 CAS，但保留可见性与顺序保证） */
    private fun compareAndSetInFlight(expected: Boolean, update: Boolean): Boolean = synchronized(this) {
        if (inFlight == expected) {
            inFlight = update
            true
        } else {
            false
        }
    }

    // ========================================================================
    // 小工具
    // ========================================================================

    private fun authToken(ctx: Context): String =
        ctx.getSharedPreferences(PAP, Context.MODE_PRIVATE)
            .getString("auth_token", "")?.trim() ?: ""

    /** 应用版本：取已安装包 versionName（与构建期 BuildConfig.VERSION_NAME 同值；本模块未开启 buildConfig 生成） */
    internal fun appVersion(ctx: Context): String = try {
        ctx.packageManager.getPackageInfo(ctx.packageName, 0).versionName ?: ""
    } catch (_: Exception) {
        ""
    }

    /** 无障碍服务是否已启用（只看开关字符串，不读任何输入内容） */
    private fun accessibilityAvailable(ctx: Context): Boolean = try {
        val enabled = android.provider.Settings.Secure.getString(
            ctx.contentResolver,
            android.provider.Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES
        )
        !enabled.isNullOrBlank() && enabled.contains("AxeuhAccessibilityService")
    } catch (_: Exception) {
        false
    }

    /** 通知敏感应用名单（prefs 里是包名；只报名单标识，不含任何通知正文） */
    private fun sensitiveApps(ctx: Context): JSONArray {
        val arr = JSONArray()
        DataCollectorService.getNotifySensitiveApps(ctx)
            .split(',', '\n', ';')
            .asSequence()
            .map { it.trim() }
            .filter { it.isNotEmpty() }
            .take(MAX_SENSITIVE_APPS)
            .forEach { arr.put(it.take(MAX_SENSITIVE_APP_LEN)) }
        return arr
    }

    /** 单个数据源条目（`running` 恒要求 `enabled`：关掉的源不会被算作在跑） */
    private fun source(
        id: String,
        name: String,
        group: String,
        enabled: Boolean,
        running: Boolean,
        config: JSONObject? = null,
        rules: JSONArray? = null
    ): JSONObject = JSONObject().apply {
        put("id", id)
        put("name", name)
        put("group", group)
        put("enabled", enabled)
        put("running", running && enabled)
        if (config != null && config.length() > 0) put("config", config)
        if (rules != null && rules.length() > 0) put("rules", rules)
    }

    /** 规则条目：键/标签/值都是非空字符串（值空串统一写「未设置」，并截断到契约上限） */
    private fun rule(key: String, label: String, value: String): JSONObject = JSONObject().apply {
        put("key", key.take(MAX_RULE_KEY))
        put("label", label.take(MAX_RULE_KEY))
        put("value", (value.ifBlank { "未设置" }).take(MAX_RULE_VALUE))
    }

    /** 毫秒时长转中文文案：整分钟说分钟，其余说秒 */
    private fun durationText(ms: Long): String = when {
        ms <= 0L -> "实时"
        ms % 60_000L == 0L -> "${ms / 60_000L} 分钟"
        else -> "${ms / 1000L} 秒"
    }

    private fun onOff(v: Boolean): String = if (v) "开启" else "关闭"

    /** 健康上传模式的中文标签（config 里保留原始值 interval/schedule） */
    private fun healthModeText(mode: String): String = when (mode) {
        DataCollectorService.HEALTH_MODE_SCHEDULE -> "定时时段"
        DataCollectorService.HEALTH_MODE_INTERVAL -> "固定间隔"
        else -> mode.ifBlank { "未设置" }
    }

    /** GPS 精度优先级的中文标签 */
    private fun gpsPriorityText(priority: String): String = when (priority) {
        DataCollectorService.GPS_PRIORITY_HIGH -> "高精度"
        DataCollectorService.GPS_PRIORITY_LOW_POWER -> "低功耗"
        DataCollectorService.GPS_PRIORITY_BALANCED -> "均衡"
        else -> priority.ifBlank { "未设置" }
    }

    /** ISO 8601（带本地时区偏移，如 `2026-11-30T00:45:00+08:00`） */
    internal fun isoTime(atMillis: Long): String =
        SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ssXXX", Locale.getDefault()).format(Date(atMillis))
}
