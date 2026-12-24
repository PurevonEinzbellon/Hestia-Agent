package hestia.android

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import java.nio.charset.StandardCharsets

@OptIn(ExperimentalMaterial3Api::class)
class MainActivity : ComponentActivity() {
    private lateinit var queue: ReminderQueueStore

    private data class InitialState(val snapshot: HandoffSnapshot?, val error: String?)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        queue = ReminderQueueStore(getSharedPreferences("m5_queue", MODE_PRIVATE))
        val initial = loadInitialSnapshot()
        setContent {
            var snapshot by remember { mutableStateOf(initial.snapshot) }
            var error by remember { mutableStateOf(initial.error) }
            MaterialTheme {
                Scaffold(topBar = { TopAppBar(title = { Text("Hestia · 手机提醒") }) }) { padding ->
                    Column(
                        modifier = Modifier.fillMaxSize().padding(padding).padding(horizontal = 16.dp),
                        verticalArrangement = Arrangement.spacedBy(12.dp),
                    ) {
                        Text("M5 开发包 · 只读本地队列", style = MaterialTheme.typography.titleMedium)
                        Text(
                            "未连接 Core。这里展示的是已导入快照，不代表配对、投递或系统通知已完成。",
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        if (error != null) Text("快照已拒绝：$error", color = MaterialTheme.colorScheme.error)
                        Button(onClick = {
                            queue.clear()
                            snapshot = null
                            error = null
                        }) { Text("清除本机队列") }
                        if (snapshot == null) {
                            Text("当前没有本机登记的提醒。")
                        } else {
                            LazyColumn(
                                contentPadding = PaddingValues(bottom = 24.dp),
                                verticalArrangement = Arrangement.spacedBy(10.dp),
                            ) {
                                items(snapshot!!.tasks, key = { it.target }) { task -> ReminderCard(task) }
                            }
                        }
                    }
                }
            }
        }
    }

    private fun loadInitialSnapshot(): InitialState {
        val extra = intent.getStringExtra(EXTRA_SNAPSHOT)
        if (extra != null) {
            return runCatching { InitialState(queue.save(extra), null) }
                .getOrElse { InitialState(null, (it as? SnapshotRejected)?.code ?: "invalid_snapshot") }
        }
        if (queue.hasSavedSnapshot()) {
            return runCatching { InitialState(queue.load(), null) }
                .getOrElse { InitialState(null, (it as? SnapshotRejected)?.code ?: "invalid_saved_snapshot") }
        }
        val raw = assets.open("m5_snapshot.json").use { it.readBytes().toString(StandardCharsets.UTF_8) }
        return runCatching { InitialState(queue.save(raw), null) }
            .getOrElse { InitialState(null, (it as? SnapshotRejected)?.code ?: "invalid_asset_snapshot") }
    }

    companion object { const val EXTRA_SNAPSHOT = "hestia.snapshot" }
}

@androidx.compose.runtime.Composable
private fun ReminderCard(task: ReminderRecord) {
    Card(modifier = Modifier.fillMaxWidth()) {
        Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(5.dp)) {
            Text(task.title, style = MaterialTheme.typography.titleLarge)
            Text("实例：${task.target}")
            Text("状态：${task.handoff.phase.label}")
            Text("归属：${task.owner} · ${if (task.pending) "待核" else "无待核"}")
            Text("修订：${task.revision} · 控制版本：${task.controlVersion}")
        }
    }
}
