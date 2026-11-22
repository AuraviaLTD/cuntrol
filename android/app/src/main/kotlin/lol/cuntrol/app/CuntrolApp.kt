package lol.cuntrol.app

import android.app.Application

class CuntrolApp : Application() {
    override fun onCreate() {
        super.onCreate()
        Repo.init(this)
        // Before any FCM message is handled in this process: Firebase starts from the project Cuntrol named.
        Push.firebase(this)
        Notifier.channels(this)
        Work.schedule(this)
        // An answer queued before the app was closed goes out as soon as possible.
        if (Repo.ops.value.any { it.state.active }) Work.sendSoon(this)
    }
}
