package com.wingwatch.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ServerDiscoveryTest {
    private fun expectIllegal(block: () -> Unit) {
        try {
            block()
            throw AssertionError("expected IllegalArgumentException")
        } catch (_: IllegalArgumentException) {
            // expected
        }
    }

    @Test
    fun normalizeServerUrlDefaultsToHttpsForPublicHosts() {
        assertEquals("https://wingwatch.example.com", ServerDiscovery.normalizeServerUrl("wingwatch.example.com/"))
        assertEquals("https://wingwatch.example.com", ServerDiscovery.normalizeServerUrl("  https://wingwatch.example.com///  "))
        assertEquals("https://wingwatch.example.com:8443", ServerDiscovery.normalizeServerUrl("wingwatch.example.com:8443"))
        assertEquals("https://wingwatch.example.com/app", ServerDiscovery.normalizeServerUrl("https://wingwatch.example.com/app/"))
        assertEquals("", ServerDiscovery.normalizeServerUrl("   "))
    }

    @Test
    fun normalizeServerUrlAllowsHttpOnlyForPrivateAndLocalHosts() {
        assertEquals("http://192.168.1.20:8000", ServerDiscovery.normalizeServerUrl("http://192.168.1.20:8000/"))
        assertEquals("http://10.0.2.2:8000", ServerDiscovery.normalizeServerUrl("10.0.2.2:8000"))
        assertEquals("http://localhost:8000", ServerDiscovery.normalizeServerUrl("localhost:8000"))
        assertEquals("http://127.0.0.1:8000", ServerDiscovery.normalizeServerUrl("127.0.0.1:8000"))
        assertEquals("http://172.20.1.5:8000", ServerDiscovery.normalizeServerUrl("172.20.1.5:8000"))
    }

    @Test
    fun normalizeServerUrlRejectsUnsafeOrMalformedInputs() {
        expectIllegal { ServerDiscovery.normalizeServerUrl("http://wingwatch.example.com") }
        expectIllegal { ServerDiscovery.normalizeServerUrl("ftp://wingwatch.example.com") }
        expectIllegal { ServerDiscovery.normalizeServerUrl("http://user:pass@192.168.1.2:8000") }
        expectIllegal { ServerDiscovery.normalizeServerUrl("http://") }
        expectIllegal { ServerDiscovery.normalizeServerUrl("https:///") }
        expectIllegal { ServerDiscovery.normalizeServerUrl("http:") }
        expectIllegal { ServerDiscovery.normalizeServerUrl("not a url with space") }
    }

    @Test
    fun isPrivateOrLocalHostRecognizesPrivateRangesAndHostnames() {
        listOf(
            "localhost", "127.0.0.1", "::1", "[::1]", "fc00::1", "fd12::1", "fe80::1", "[fe80::1]",
            "10.0.0.1", "192.168.0.1", "172.16.0.1", "172.31.255.255"
        ).forEach { host ->
            assertTrue("expected private host: $host", ServerDiscovery.isPrivateOrLocalHost(host))
        }
        listOf(
            "8.8.8.8", "example.com", "172.15.0.1", "172.32.0.1", "192.168.1",
            "192.168.1.300", "192.169.1.1", "10.0.0", "11.0.0.1"
        ).forEach { host ->
            assertFalse("expected public host: $host", ServerDiscovery.isPrivateOrLocalHost(host))
        }
    }

    @Test
    fun normalizeServerUrlDefaultsToHttpsForPublicIpAddress() {
        assertEquals("https://115.29.162.197", ServerDiscovery.normalizeServerUrl("115.29.162.197"))
        assertEquals("https://115.29.162.197", ServerDiscovery.normalizeServerUrl("  https://115.29.162.197/  "))
        assertEquals("https://115.29.162.197:8443/app", ServerDiscovery.normalizeServerUrl("115.29.162.197:8443/app/"))
        expectIllegal { ServerDiscovery.normalizeServerUrl("http://115.29.162.197") }
    }

    @Test
    fun isAllowedProbeUrlAllowsHttpsAndPrivateHttpOnly() {
        assertTrue(ServerDiscovery.isAllowedProbeUrl("https://115.29.162.197/health"))
        assertTrue(ServerDiscovery.isAllowedProbeUrl("https://wingwatch.example.com/health"))
        assertTrue(ServerDiscovery.isAllowedProbeUrl("http://192.168.1.20:8000/health"))
        assertTrue(ServerDiscovery.isAllowedProbeUrl("http://10.0.2.2:8000/health"))
        assertTrue(ServerDiscovery.isAllowedProbeUrl("http://127.0.0.1:8000/health"))
        assertFalse(ServerDiscovery.isAllowedProbeUrl("http://115.29.162.197/health"))
        assertFalse(ServerDiscovery.isAllowedProbeUrl("http://wingwatch.example.com/health"))
        assertFalse(ServerDiscovery.isAllowedProbeUrl("ftp://192.168.1.20/health"))
        assertFalse(ServerDiscovery.isAllowedProbeUrl("not a url"))
    }

    @Test
    fun buildConfigInjectsConfiguredDefaultServerUrl() {
        assertEquals("https://115.29.162.197", BuildConfig.DEFAULT_SERVER_URL)
    }
}
