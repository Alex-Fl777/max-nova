package org.maxnova.installer

import android.os.Bundle
import android.widget.Button
import android.widget.EditText
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import java.util.concurrent.Executors

class MainActivity : AppCompatActivity() {
    private val executor = Executors.newSingleThreadExecutor()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        val etIp = findViewById<EditText>(R.id.etIp)
        val etPort = findViewById<EditText>(R.id.etPort)
        val etPass = findViewById<EditText>(R.id.etPass)
        val etBaseUrl = findViewById<EditText>(R.id.etBaseUrl)
        val btnInstall = findViewById<Button>(R.id.btnInstall)
        val btnRollback = findViewById<Button>(R.id.btnRollback)
        val tvLog = findViewById<TextView>(R.id.tvLog)

        fun log(line: String) {
            runOnUiThread { tvLog.append("\n$line") }
        }

        fun setBusy(busy: Boolean) {
            runOnUiThread {
                btnInstall.isEnabled = !busy
                btnRollback.isEnabled = !busy
            }
        }

        btnInstall.setOnClickListener {
            val ip = etIp.text.toString().trim()
            val port = etPort.text.toString().trim().toIntOrNull() ?: 2222
            val pass = etPass.text.toString()
            val baseUrl = etBaseUrl.text.toString().trim().trimEnd('/')
            if (ip.isEmpty()) {
                tvLog.text = "Укажите IP-адрес Станции Макс."
                return@setOnClickListener
            }
            tvLog.text = "[*] Запуск установки на $ip:$port..."
            setBusy(true)
            executor.execute {
                try {
                    MaxNovaInstaller(cacheDir, ::log).install(ip, port, pass, baseUrl)
                } catch (e: Exception) {
                    log("[ERR] ${e.message}")
                } finally {
                    setBusy(false)
                }
            }
        }

        btnRollback.setOnClickListener {
            val ip = etIp.text.toString().trim()
            val port = etPort.text.toString().trim().toIntOrNull() ?: 2222
            val pass = etPass.text.toString()
            if (ip.isEmpty()) {
                tvLog.text = "Укажите IP-адрес Станции Макс."
                return@setOnClickListener
            }
            tvLog.text = "[*] Откат из .bak на $ip:$port..."
            setBusy(true)
            executor.execute {
                try {
                    MaxNovaInstaller(cacheDir, ::log).rollback(ip, port, pass)
                } catch (e: Exception) {
                    log("[ERR] ${e.message}")
                } finally {
                    setBusy(false)
                }
            }
        }
    }

    override fun onDestroy() {
        executor.shutdownNow()
        super.onDestroy()
    }
}
