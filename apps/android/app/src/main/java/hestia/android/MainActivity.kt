package hestia.android

import android.Manifest
import android.content.pm.PackageManager
import android.os.Bundle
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
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.lifecycle.ViewModelProvider
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions

@OptIn(ExperimentalMaterial3Api::class)
class MainActivity : ComponentActivity() {
    private lateinit var model: PairingController
    private lateinit var scan: ActivityResultLauncher<ScanOptions>

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        model = ViewModelProvider(this)[PairingModel::class.java].controller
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
                Scaffold(topBar = { TopAppBar(title = { Text("Hestia · M5B 同网配对") }) }) { padding ->
                    Column(Modifier.fillMaxSize().padding(padding).verticalScroll(rememberScrollState()).padding(16.dp),
                        verticalArrangement = Arrangement.spacedBy(12.dp)) {
                        Text("连接状态：$status")
                        Text("仅传输本次隔离 Core 合成的测试快照，不读取个人提醒库。")
                        if (link == null && !damaged) {
                            Button(enabled = !busy, onClick = {
                                if (ContextCompat.checkSelfPermission(this@MainActivity,
                                        Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                                    scanNow()
                                } else camera.launch(Manifest.permission.CAMERA)
                            }) { Text("扫码配对") }
                        } else {
                            if (!damaged && link?.attempt != null) {
                                Text("确认码：" + link.attempt.take(8).uppercase())
                                Button(enabled = !busy, onClick = model::confirm) {
                                    Text("两端一致，确认并核对配对")
                                }
                            } else if (!damaged && link != null) {
                                Button(enabled = !busy, onClick = model::refresh) { Text("连接并读取测试快照") }
                            }
                            if (!damaged && link != null) {
                                Button(enabled = !busy, onClick = { model.forget(remote = true) }) {
                                    Text("请求 Mac 撤销配对")
                                }
                            }
                            Button(enabled = !busy, onClick = { model.forget(remote = false) }) {
                                Text("只删除本机密钥")
                            }
                        }
                        if (record != null) ReminderCard(record)
                        else if (!busy && !damaged) Text("当前没有可展示的测试快照。")
                    }
                }
            }
        }
    }

    private fun scanNow() {
        scan.launch(ScanOptions().setPrompt("扫描 Mac 上的一次性二维码")
            .setBeepEnabled(false).setOrientationLocked(true))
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
