package com.xehuri.kinship.transport

import com.google.common.truth.Truth.assertThat
import org.junit.Test

/**
 * [preferredLoginBaseUrl] 的纯函数单测。
 *
 * 说明：本仓库未启用 useJUnitPlatform（见 `PcmCheckpointWriterTest` 注释），
 * `org.junit.jupiter` 注解的测试不会被发现执行，故与 `transport/` 其余测试保持一致，
 * 沿用仓库内实际可运行的 JUnit4 + Truth。
 */
class TierBaseUrlTest {

    private fun parsed(raw: String): HttpAddress = HttpAddress.parse(raw).getOrThrow()

    private fun networkTier(
        id: String,
        order: Int,
        url: String,
        enabled: Boolean = true,
    ): Tier = Tier(
        id = id,
        order = order,
        kind = TierKind.NETWORK_ADDRESS,
        transportHint = TransportHint.DIRECT,
        target = TierTarget.Network(parsed(url)),
        enabled = enabled,
        label = id,
    )

    private fun p2pTier(id: String, order: Int): Tier = Tier(
        id = id,
        order = order,
        kind = TierKind.P2P,
        transportHint = TransportHint.UNKNOWN,
        target = TierTarget.Peer("peer-$id"),
        label = id,
    )

    private fun configOf(
        vararg tiers: Tier,
        activeTierId: String? = null,
    ): TierConfig = TierConfig(
        tiers = tiers.toList(),
        selection = TierSelection(activeTierId = activeTierId),
    )

    @Test
    fun `active tier id wins even when it is not first by order`() {
        val config = configOf(
            networkTier("local", 0, "http://localhost:8768"),
            networkTier("hxy", 1, "https://hxy.health.xehuri.top"),
            activeTierId = "hxy",
        )

        assertThat(preferredLoginBaseUrl(config)).isEqualTo("https://hxy.health.xehuri.top:443")
    }

    @Test
    fun `non loopback tier is preferred when active tier is null`() {
        val config = configOf(
            networkTier("local", 0, "http://localhost:8768"),
            networkTier("hxy", 1, "https://hxy.health.xehuri.top"),
        )

        assertThat(preferredLoginBaseUrl(config)).isEqualTo("https://hxy.health.xehuri.top:443")
    }

    @Test
    fun `loopback is used when it is the only network tier`() {
        val config = configOf(networkTier("local", 0, "http://localhost:8768"))

        assertThat(preferredLoginBaseUrl(config)).isEqualTo("http://localhost:8768")
    }

    @Test
    fun `no network tier yields null`() {
        assertThat(preferredLoginBaseUrl(TierConfig())).isNull()
        assertThat(preferredLoginBaseUrl(configOf(p2pTier("p2p", 0)))).isNull()
    }

    @Test
    fun `disabled tiers are ignored`() {
        val config = configOf(
            networkTier("hxy", 0, "https://hxy.health.xehuri.top", enabled = false),
            networkTier("local", 1, "http://127.0.0.1:8768"),
            activeTierId = "hxy",
        )

        assertThat(preferredLoginBaseUrl(config)).isEqualTo("http://127.0.0.1:8768")
    }

    @Test
    fun `custom loopback predicate is honoured`() {
        val config = configOf(
            networkTier("internal", 0, "https://internal.example"),
            networkTier("hxy", 1, "https://hxy.health.xehuri.top"),
        )

        assertThat(
            preferredLoginBaseUrl(config) { host -> host == "internal.example" }
        ).isEqualTo("https://hxy.health.xehuri.top:443")
    }
}
