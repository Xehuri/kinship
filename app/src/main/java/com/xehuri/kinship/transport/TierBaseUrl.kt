package com.xehuri.kinship.transport

import android.content.Context
import com.xehuri.kinship.config.ServerConfig

/**
 * 选择登录/首屏应使用的服务器基址：
 * 1. selection.activeTierId 指向的启用网络层；
 * 2. 否则第一个启用的非 loopback 网络层；
 * 3. 否则第一个启用的网络层；
 * 4. 都没有返回 null。
 *
 * 只接受 TierKind.NETWORK_ADDRESS；返回值是 address.origin.toString()
 * （如 https://hxy.health.xehuri.top）。TierRuntime 异步 bootstrap 完成前，
 * 设置页可先用本函数把登录地址对齐到 network_config_v1，避免登录打到默认地址。
 */
internal fun preferredLoginBaseUrl(
    config: TierConfig,
    isLoopback: (host: String) -> Boolean = { host ->
        val h = host.trim().lowercase()
        h == "localhost" || h == "::1" || h.startsWith("127.")
    },
): String? {
    val candidates = config.sortedTiers().mapNotNull { tier ->
        if (!tier.enabled || tier.kind != TierKind.NETWORK_ADDRESS) return@mapNotNull null
        val address = (tier.target as? TierTarget.Network)?.address ?: return@mapNotNull null
        tier.id to address
    }
    if (candidates.isEmpty()) return null

    val activeId = config.selection.activeTierId
    val chosen = candidates.firstOrNull { activeId != null && it.first == activeId }
        ?: candidates.firstOrNull { !isLoopback(it.second.host) }
        ?: candidates.first()
    return chosen.second.origin.toString()
}

/**
 * 把 network_config_v1 里选中的网络层写进 [ServerConfig.BASE_URL]。
 *
 * 设置页与 MainActivity 都在 TierRuntime 异步 bootstrap 之前调用它，
 * 否则拥有合法 token 的冷启动 WebView 也会去默认的 localhost 地址。
 *
 * @param context 任意 Context；内部使用 applicationContext。
 */
fun hydrateServerBaseUrl(context: Context) {
    val store = TierStore.shared(context)
    val config = store.load()
    if (store.readOnly) return
    preferredLoginBaseUrl(config)?.let { ServerConfig.update(it) }
}

/**
 * 初始化 ServerConfig 后立即按 network_config_v1 对齐 BASE_URL。
 * 所有后台/冷启动入口必须走这里，避免 ServerConfig.init() 把 BASE_URL
 * 重置成默认 localhost。
 */
fun initServerBaseUrl(context: Context) {
    val appContext = context.applicationContext
    ServerConfig.init(appContext)
    hydrateServerBaseUrl(appContext)
}
