package com.remembrancer.mobile

import android.app.Application
import android.app.NotificationChannel
import android.app.NotificationManager

class RemApp : Application() {
    // NOTE: no androidx.work Configuration.Provider here - WorkManager keeps
    // its default initializer (implementing Provider would demand manifest
    // surgery; nothing v0 needs custom worker config).
    override fun onCreate() {
        super.onCreate()
        SessionsStore.init(this)
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(
            CHANNEL_RECORDING, "Recording",
            NotificationManager.IMPORTANCE_LOW))
        nm.createNotificationChannel(NotificationChannel(
            CHANNEL_STATUS, "Meeting status",
            NotificationManager.IMPORTANCE_DEFAULT))
    }

    companion object {
        const val CHANNEL_RECORDING = "recording"
        const val CHANNEL_STATUS = "status"
    }
}
