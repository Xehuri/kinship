package com.xehuri.kinship.transport

import android.content.Context
import android.content.SharedPreferences
import androidx.test.core.app.ApplicationProvider
import com.google.common.truth.Truth.assertThat
import com.xehuri.kinship.config.ServerConfig
import org.junit.After
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * [initServerBaseUrl] 的回归测试（Robolectric + JUnit4 + Truth）。
 *
 * 背景：手机 prefs 里只有 `network_config_v1`（active 网络层 hxy:8443）、没有旧版
 * `server_url` 键。`ServerConfig.init()` 在 `server_url` 缺失时回退默认
 * `http://localhost:8768`，后台/冷启动入口一旦只调 init，就会把 BASE_URL 重置成
 * localhost，App 随之从 hxy 掉回 127.0.0.1。本测试锁定两条不变式：init 之后必须按
 * network_config_v1 对齐；重复调用不得回落默认地址。
 *
 * 说明：本仓库未启用 useJUnitPlatform（见 `TierBaseUrlTest` 注释），JUnit5 注解不会
 * 被发现执行，故沿用 JUnit4 + Truth。
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class ServerBaseUrlInitTest {

    private lateinit var context: Context
    private lateinit var prefs: SharedPreferences

    private val hxyUrl = "https://hxy.health.xehuri.top:8443"
    private val defaultUrl = "http://localhost:8768"

    @Before
    fun setUp() {
        context = ApplicationProvider.getApplicationContext()
        prefs = context.getSharedPreferences(TierStore.PREFS_NAME, Context.MODE_PRIVATE)
        resetState()
    }

    @After
    fun tearDown() {
        resetState()
    }

    /** 清理 prefs 与进程内单例（shared TierStore / active tier profile），避免污染其他测试。 */
    private fun resetState() {
        TierStore.resetSharedForTest()
        prefs.edit().clear().commit()
        ServerConfig.resetActiveTierProfile()
        ServerConfig.init(context)
    }

    /** 按线上手机实况写入 network_config_v1：active 网络层为 hxy:8443，且没有旧版 server_url 键。 */
    private fun seedHxyTierConfig() {
        val tier = Tier(
            id = "hxy",
            order = 0,
            kind = TierKind.NETWORK_ADDRESS,
            transportHint = TransportHint.DIRECT,
            target = TierTarget.Network(HttpAddress.parse(hxyUrl).getOrThrow()),
            family = AddressFamily.PREFER_V6,
            tls = TlsPolicy.System,
            enabled = true,
            label = "hxy",
        )
        TierStore(prefs).save(
            TierConfig(
                tiers = listOf(tier),
                selection = TierSelection(mode = SelectionMode.AUTO_CHAIN, activeTierId = tier.id),
            )
        )
    }

    @Test
    fun `initServerBaseUrl aligns BASE_URL with the active network tier`() {
        seedHxyTierConfig()
        // 根因场景：只有 network_config_v1，没有旧版 server_url 键，init 会把地址重置成默认值。
        assertThat(prefs.contains(TierStore.KEY_SERVER_URL)).isFalse()
        assertThat(ServerConfig.BASE_URL).isEqualTo(defaultUrl)

        initServerBaseUrl(context)

        assertThat(ServerConfig.BASE_URL).isEqualTo(hxyUrl)
        assertThat(ServerConfig.BASE_URL).isNotEqualTo(defaultUrl)
    }

    @Test
    fun `repeated initServerBaseUrl keeps the tier address instead of resetting to localhost`() {
        seedHxyTierConfig()

        initServerBaseUrl(context)
        initServerBaseUrl(context)
        initServerBaseUrl(context)

        assertThat(ServerConfig.BASE_URL).isEqualTo(hxyUrl)
    }
}
