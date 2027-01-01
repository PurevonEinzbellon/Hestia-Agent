package hestia.android

import android.Manifest
import android.content.pm.PackageManager
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import androidx.activity.ComponentActivity
import androidx.activity.result.ActivityResultLauncher
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.produceState
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.lifecycle.ViewModelProvider
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions
import kotlinx.coroutines.delay

@OptIn(ExperimentalMaterial3Api::class)
class MainActivity : ComponentActivity() {
    private lateinit var model: PairingController
    private lateinit var scan: ActivityResultLauncher<ScanOptions>
    private lateinit var notifications: ActivityResultLauncher<String>

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        model = ViewModelProvider(this)[PairingModel::class.java].controller
        notifications = registerForActivityResult(ActivityResultContracts.RequestPermission()) {
            model.refreshCheckpoint()
        }
        scan = registerForActivityResult(ScanContract()) { result ->
            result.contents?.let(model::join)
        }
        val camera = registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
            if (granted) scanNow() else model.cameraDenied()
        }
        setContent {
            val (status, link, record, damaged) = model.panel
            val busy = model.busy
            MaterialTheme {
                Scaffold(topBar = { TopAppBar(title = { Text("Hestia · 同网对账") }) }) { padding ->
                    Column(Modifier.fillMaxSize().padding(padding).verticalScroll(rememberScrollState()).padding(16.dp),
                        verticalArrangement = Arrangement.spacedBy(12.dp)) {
                        Text("连接状态：$status")
                        Text("开发环境 · 仅限隔离提醒，不读取个人库；登记通知为无声。")
                        if (link == null && !damaged) {
                            Button(enabled = !busy, onClick = {
                                if (ContextCompat.checkSelfPermission(this@MainActivity,
                                        Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                                    scanNow()
                                } else camera.launch(Manifest.permission.CAMERA)
                            }) { Text("扫码配对") }
                        } else {
                            if (model.panel.orphaned) {
                                Text("旧手机系统登记责任待核。旧配对密钥已不可用，清理后不能恢复该实例；请先在 Mac 撤销并核对旧责任。")
                            }
                            if (!damaged && link?.attempt != null) {
                                Text("确认码：" + link.attempt.take(8).uppercase())
                                Button(enabled = !busy, onClick = model::confirm) {
                                    Text("两端一致，确认并核对配对")
                                }
                            } else if (!damaged && link != null) {
                                Button(enabled = !busy, onClick = { model.reconcile() }) {
                                    Text("同步 M5C 提醒与回执")
                                }
                                model.panel.checkpoint?.let {
                                    BusinessCard(it, busy) { action -> model.reconcile(action) }
                                    val time = System.currentTimeMillis() / 1000
                                    if (it.event.phase in setOf("yielded", "phone_active", "phone_verified") &&
                                        !it.event.obsolete && !it.event.closed && it.event.savedId != null &&
                                        time < it.event.validUntil &&
                                        (it.event.phase != "yielded" || time < checkNotNull(it.event.activateBy)) &&
                                        it.registration?.state !in setOf("fired", "canceled")) {
                                        Button(enabled = !busy, onClick = ::registerReminder) {
                                            Text("登记此提醒到手机并核实")
                                        }
                                    }
                                }
                                Button(enabled = !busy, onClick = model::checkStatus) { Text("仅核对配对状态") }
                                Button(enabled = !busy, onClick = model::refresh) { Text("连接并读取测试快照") }
                            }
                            if (!damaged && link != null) {
                                Button(enabled = !busy, onClick = { model.forget(remote = true) }) {
                                    Text("请求 Mac 撤销配对")
                                }
                            }
                            Button(enabled = !busy, onClick = { model.forget(remote = false) }) {
                                Text(if (damaged) "清理本机配对记录和密钥" else "只删除本机密钥")
                            }
                        }
                        if (record != null) ReminderCard(record)
                        else if (!busy && !damaged && link?.paired == true) Text("M5B 测试快照与对账记录独立。")
                    }
                }
            }
        }
    }

    private fun scanNow() {
        scan.launch(ScanOptions().setPrompt("扫描 Mac 上的一次性二维码")
            .setBeepEnabled(false).setOrientationLocked(true))
    }

    private fun registerReminder() {
        val ready = AndroidSystemAlarm(this).readiness()
        if (!ready.notifications) {
            val asked = getSharedPreferences("m5d_permissions", MODE_PRIVATE)
                .getBoolean("notification_requested", false)
            if (Build.VERSION.SDK_INT >= 33 &&
                ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) !=
                    PackageManager.PERMISSION_GRANTED && !asked) {
                getSharedPreferences("m5d_permissions", MODE_PRIVATE).edit()
                    .putBoolean("notification_requested", true).apply()
                notifications.launch(Manifest.permission.POST_NOTIFICATIONS)
            } else {
                startActivity(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                    .putExtra(Settings.EXTRA_APP_PACKAGE, packageName))
            }
            return
        }
        if (!ready.exact) {
            startActivity(Intent(Settings.ACTION_REQUEST_SCHEDULE_EXACT_ALARM,
                Uri.parse("package:$packageName")))
            return
        }
        model.register()
    }

    override fun onResume() {
        super.onResume()
        if (::model.isInitialized) model.refreshCheckpoint()
    }
}

@androidx.compose.runtime.Composable
private fun ReminderCard(task: ReminderRecord) {
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(5.dp)) {
            Text(task.title, style = MaterialTheme.typography.titleLarge)
            Text("测试实例：${task.target}")
            if (task.staleEvidence) {
                Text("旧版交接证据 · 待核，不可执行")
                Text("证据版本：${task.handoff.taskRevision} · 控制：${task.handoff.controlVersion}")
            } else {
                Text("状态：${task.handoff.phase.label}")
            }
            Text("归属：${task.owner} · ${if (task.pending) "待核" else "无待核"}")
            Text("修订：${task.revision} · 控制版本：${task.controlVersion}")
        }
    }
}

@androidx.compose.runtime.Composable
private fun BusinessCard(saved: Checkpoint, busy: Boolean, send: (String) -> Unit) {
    val event = saved.event
    val enabled = !busy && saved.pending == null && !event.closed
    val now = produceState(System.currentTimeMillis() / 1000, event.stamp) {
        do {
            value = System.currentTimeMillis() / 1000
            delay(1000)
        } while (value < event.validUntil && !event.closed)
    }
    val time = java.text.DateFormat.getDateTimeInstance(java.text.DateFormat.SHORT, java.text.DateFormat.SHORT)
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text("M5C 对账提醒", style = MaterialTheme.typography.titleLarge)
            Text("上次取得的版本 · 离线时 Mac 可能已有变化")
            Text("实例  " + event.instance, style = MaterialTheme.typography.bodySmall)
            Text("修订 ${event.revision}  ·  控制 ${event.control}  ·  交接代次 ${event.generation}")
            Text("原定 " + time.format(java.util.Date(event.due * 1000)))
            Text(if (event.cancelled) "已取消" else if (event.stopped) "已停催" else "委托已受理")
            if (event.acknowledged) Text("已知晓，不代表完成")
            Text("受理回执 " + event.acceptance.take(10))
            Text(if (event.savedId == null) "手机已保存 · Core 回执待核"
                else "手机已保存 · Core 已核对 " + event.savedId.take(10))
            Text(event.assignment(now.value))
            Text(when (saved.registration?.state) {
                "scheduled" -> "Android 已接受系统登记。Core 阶段：${event.phase}"
                "fired" -> "系统已触发登记；通知是否实际展示未确认。"
                "permission_missing" -> "系统权限已缺失，登记待恢复。"
                "prepared" -> "登记准备已写入本机，系统登记待核。"
                "canceled" -> "本机登记已取消。"
                else -> "手机系统未登记"
            })
            Text("通知实际展示：未确认")
            saved.lastControl?.let { Text("上次控制回执 " + it.take(10)) }
            if (saved.conflict) Text("版本已变化，旧操作未生效。请按当前状态核对。")
            saved.pending?.let {
                Text((if (it == "stop") "停催" else "知道了") + "已存本机，Core 结果待核。请重连同步。")
            }
            if (!event.closed) {
                Button(enabled = enabled && !event.acknowledged, onClick = { send("ack") }) { Text("知道了") }
                Button(enabled = enabled, onClick = { send("stop") }) { Text("停止催促") }
            }
        }
    }
}
