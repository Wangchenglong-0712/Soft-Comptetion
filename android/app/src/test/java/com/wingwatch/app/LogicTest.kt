package com.wingwatch.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LogicTest {
    @Test
    fun validatePaymentProofAcceptsPriceDifferenceForReceiptRecording() {
        val body = validatePaymentProof("FLIGGY20261222", "900", 960)
        assertEquals("FLIGGY20261222", body.orderNo)
        assertEquals(900, body.paidAmount)
    }

    @Test
    fun validatePaymentProofRejectsMalformedInputs() {
        try {
            validatePaymentProof("bad no!", "", 960)
            throw AssertionError("expected invalid order number to fail")
        } catch (_: IllegalArgumentException) {
            // expected
        }
        try {
            validatePaymentProof("", "1.5", 960)
            throw AssertionError("expected non-integer amount to fail")
        } catch (_: IllegalArgumentException) {
            // expected
        }
        val empty = validatePaymentProof("", "", 960)
        assertNull(empty.orderNo)
        assertNull(empty.paidAmount)
    }

    @Test
    fun formatHelpersStayStable() {
        assertEquals("02:05", formatCountdown(125))
        assertEquals("00:00", formatCountdown(-3))
        assertEquals("2月14日", formatDate("2027-02-14"))
        assertTrue(orderStatusLabel("awaiting_payment").contains("待付款"))
    }

    @Test
    fun normalizeServerUrlRequiresHttpsForPublicHosts() {
        assertEquals(
            "https://wingwatch.example.com",
            ServerDiscovery.normalizeServerUrl("wingwatch.example.com/")
        )
        try {
            ServerDiscovery.normalizeServerUrl("http://wingwatch.example.com")
            throw AssertionError("public http URL must be rejected")
        } catch (_: IllegalArgumentException) {
            // expected
        }
        assertEquals(
            "http://192.168.1.20:8000",
            ServerDiscovery.normalizeServerUrl("http://192.168.1.20:8000/")
        )
        assertEquals(
            "http://10.0.2.2:8000",
            ServerDiscovery.normalizeServerUrl("10.0.2.2:8000")
        )
        assertFalse(ServerDiscovery.isPrivateOrLocalHost("8.8.8.8"))
        assertTrue(ServerDiscovery.isPrivateOrLocalHost("172.20.1.5"))
    }
}
