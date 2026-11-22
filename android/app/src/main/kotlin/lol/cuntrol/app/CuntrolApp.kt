package lol.cuntrol.app

import android.app.Application

class CuntrolApp : Application() {
    override fun onCreate() {
        super.onCreate()
        Repo.init(this)
        Notifier.channels(this)
        Work.schedule(this)
        // An answer queued before the app was closed goes out as soon as possible.
        if (Repo.ops.value.any { it.state.active }) Work.sendSoon(this)
    }
}
