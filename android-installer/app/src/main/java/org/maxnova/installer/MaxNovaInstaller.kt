package org.maxnova.installer

import com.jcraft.jsch.ChannelExec
import com.jcraft.jsch.ChannelSftp
import com.jcraft.jsch.JSch
import com.jcraft.jsch.Session
import java.io.ByteArrayOutputStream
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest
import java.util.Properties

class MaxNovaInstaller(
    private val cacheDir: File,
    private val log: (String) -> Unit
) {
    private val assets = listOf("pulsar-max-stripped", "ocean.dex", "station-ui.tar.gz")

    fun install(host: String, port: Int, password: String, baseUrl: String) {
        val workDir = File(cacheDir, "maxnova_dl").apply {
            deleteRecursively()
            mkdirs()
        }

        log("[1/5] Скачивание SHA256SUMS...")
        val sumsFile = File(workDir, "SHA256SUMS")
        val expectedHashes = try {
            download("$baseUrl/SHA256SUMS", sumsFile)
            parseSha256Sums(sumsFile.readText())
        } catch (e: Exception) {
            log("[!] SHA256SUMS недоступен (${e.message}) — проверка будет пропущена.")
            emptyMap()
        }

        for (name in assets) {
            log("[2/5] Скачивание $name...")
            val dest = File(workDir, name)
            download("$baseUrl/$name", dest)
            val exp = expectedHashes[name]
            if (exp != null) {
                val got = sha256Hex(dest)
                if (!got.equals(exp, ignoreCase = true)) {
                    throw IllegalStateException("SHA-256 mismatch for $name: expected $exp, got $got")
                }
                log("      SHA-256 OK")
            }
        }

        log("[3/5] Подключение по SSH к root@$host:$port...")
        val session = connectSsh(host, port, password)
        try {
            val platform = exec(session, "getprop ro.yndx.quasar.platform").trim()
            if (platform != "yandexstation_2") {
                throw IllegalStateException("Неподдерживаемая платформа: '$platform' (ожидалась yandexstation_2)")
            }
            val uid = exec(session, "id -u").trim()
            if (uid != "0") {
                throw IllegalStateException("SSH не имеет прав root (uid=$uid)")
            }

            log("[4/5] Бэкап .bak и загрузка файлов в /data/...")
            exec(
                session,
                "mkdir -p /data/pulsar-max/bin /data/station-ui/www/cgi-bin /data/station-ui/state /data/local/tmp/maxnova_stage && " +
                    "([ -f /data/pulsar-max/bin/pulsar-max ] && cp -f /data/pulsar-max/bin/pulsar-max /data/local/tmp/pulsar-max.pre-install.bak || true) && " +
                    "([ -f /data/station-ui/ocean.dex ] && cp -f /data/station-ui/ocean.dex /data/station-ui/ocean.dex.bak || true) && " +
                    "([ -f /data/station-ui/www/index.html ] && cp -f /data/station-ui/www/index.html /data/station-ui/www/index.html.bak || true)"
            )

            sftpPut(session, File(workDir, "pulsar-max-stripped"), "/data/local/tmp/maxnova_stage/pulsar-max")
            sftpPut(session, File(workDir, "ocean.dex"), "/data/local/tmp/maxnova_stage/ocean.dex")
            sftpPut(session, File(workDir, "station-ui.tar.gz"), "/data/local/tmp/maxnova_stage/station-ui.tar.gz")

            log("[5/5] Установка и перезапуск служб...")
            exec(
                session,
                """
                set -e
                chmod 755 /data/local/tmp/maxnova_stage/pulsar-max
                mv -f /data/local/tmp/maxnova_stage/pulsar-max /data/pulsar-max/bin/pulsar-max
                mv -f /data/local/tmp/maxnova_stage/ocean.dex /data/station-ui/ocean.dex
                mkdir -p /data/local/tmp/maxnova_stage/ui
                tar -xzf /data/local/tmp/maxnova_stage/station-ui.tar.gz -C /data/local/tmp/maxnova_stage/ui
                for f in ocean_loop.sh render.awk start.sh ui_daemon.sh; do
                  [ -f "/data/local/tmp/maxnova_stage/ui/station-ui/${'$'}f" ] && cp -f "/data/local/tmp/maxnova_stage/ui/station-ui/${'$'}f" "/data/station-ui/${'$'}f"
                done
                cp -f /data/local/tmp/maxnova_stage/ui/station-ui/www/index.html /data/station-ui/www/index.html
                cp -f /data/local/tmp/maxnova_stage/ui/station-ui/www/manifest.json /data/station-ui/www/manifest.json
                cp -f /data/local/tmp/maxnova_stage/ui/station-ui/www/sw.js /data/station-ui/www/sw.js
                cp -f /data/local/tmp/maxnova_stage/ui/station-ui/www/icon.svg /data/station-ui/www/icon.svg
                cp -f /data/local/tmp/maxnova_stage/ui/station-ui/www/cgi-bin/api /data/station-ui/www/cgi-bin/api
                [ -f /data/station-ui/www/config.js ] || cp -f /data/local/tmp/maxnova_stage/ui/station-ui/www/config.js.example /data/station-ui/www/config.js
                chmod 755 /data/station-ui/*.sh /data/station-ui/www/cgi-bin/api
                chmod 644 /data/station-ui/ocean.dex /data/station-ui/render.awk /data/station-ui/www/index.html /data/station-ui/www/manifest.json /data/station-ui/www/sw.js /data/station-ui/www/icon.svg
                rm -rf /data/local/tmp/maxnova_stage
                pkill -x pulsar-max 2>/dev/null || true
                sh /data/station-ui/start.sh >/dev/null 2>&1 || true
                """.trimIndent()
            )
        } finally {
            session.disconnect()
            workDir.deleteRecursively()
        }

        Thread.sleep(3000)
        val ok = checkHttp("http://$host:8088/cgi-bin/api?cmd=status")
        if (ok) {
            log("[OK] Готово! Панель доступна: http://$host:8088/")
        } else {
            log("[!] Файлы установлены, но :8088 ещё не ответил. Проверьте через пару секунд.")
        }
    }

    fun rollback(host: String, port: Int, password: String) {
        val session = connectSsh(host, port, password)
        try {
            val out = exec(
                session,
                """
                set -e
                if [ -f /data/local/tmp/pulsar-max.pre-install.bak ]; then
                  cp -f /data/local/tmp/pulsar-max.pre-install.bak /data/pulsar-max/bin/pulsar-max
                  chmod 755 /data/pulsar-max/bin/pulsar-max
                  echo "pulsar-max restored"
                fi
                [ -f /data/station-ui/ocean.dex.bak ] && cp -f /data/station-ui/ocean.dex.bak /data/station-ui/ocean.dex && echo "ocean.dex restored"
                [ -f /data/station-ui/www/index.html.bak ] && cp -f /data/station-ui/www/index.html.bak /data/station-ui/www/index.html && echo "index.html restored"
                pkill -x pulsar-max 2>/dev/null || true
                sh /data/station-ui/start.sh >/dev/null 2>&1 || true
                """.trimIndent()
            )
            log(out.ifBlank { "Откат выполнен." })
            log("[OK] Откат завершён.")
        } finally {
            session.disconnect()
        }
    }

    private fun connectSsh(host: String, port: Int, password: String): Session {
        val jsch = JSch()
        val session = jsch.getSession("root", host, port)
        if (password.isNotEmpty()) session.setPassword(password)
        val cfg = Properties()
        cfg["StrictHostKeyChecking"] = "no"
        session.setConfig(cfg)
        session.connect(10_000)
        return session
    }

    private fun exec(session: Session, cmd: String): String {
        val ch = session.openChannel("exec") as ChannelExec
        ch.setCommand(cmd)
        val out = ByteArrayOutputStream()
        val err = ByteArrayOutputStream()
        ch.outputStream = out
        ch.setErrStream(err)
        ch.connect(10_000)
        while (!ch.isClosed) Thread.sleep(100)
        val rc = ch.exitStatus
        ch.disconnect()
        if (rc != 0) {
            throw IllegalStateException("SSH cmd failed (rc=$rc): ${err.toString("UTF-8").ifBlank { out.toString("UTF-8") }}")
        }
        return out.toString("UTF-8")
    }

    private fun sftpPut(session: Session, localFile: File, remotePath: String) {
        val sftp = session.openChannel("sftp") as ChannelSftp
        sftp.connect(10_000)
        try {
            localFile.inputStream().use { sftp.put(it, remotePath) }
        } finally {
            sftp.disconnect()
        }
    }

    private fun download(urlStr: String, dest: File) {
        var url = URL(urlStr)
        var redirects = 0
        while (redirects < 5) {
            val conn = url.openConnection() as HttpURLConnection
            conn.instanceFollowRedirects = false
            conn.connectTimeout = 10_000
            conn.readTimeout = 60_000
            val code = conn.responseCode
            if (code in 301..308) {
                val loc = conn.getHeaderField("Location") ?: throw IllegalStateException("Empty redirect")
                url = URL(url, loc)
                conn.disconnect()
                redirects++
                continue
            }
            if (code != 200) {
                conn.disconnect()
                throw IllegalStateException("HTTP $code for $urlStr")
            }
            conn.inputStream.use { inp -> dest.outputStream().use { inp.copyTo(it) } }
            conn.disconnect()
            return
        }
        throw IllegalStateException("Too many redirects for $urlStr")
    }

    private fun parseSha256Sums(text: String): Map<String, String> =
        text.lineSequence()
            .map { it.trim() }
            .filter { it.isNotEmpty() }
            .mapNotNull { line ->
                val m = Regex("^([a-fA-F0-9]{64})\\s+\\*?(.+)$").find(line) ?: return@mapNotNull null
                m.groupValues[2].trim() to m.groupValues[1].lowercase()
            }.toMap()

    private fun sha256Hex(file: File): String {
        val md = MessageDigest.getInstance("SHA-256")
        file.inputStream().use { inp ->
            val buf = ByteArray(8192)
            while (true) {
                val n = inp.read(buf)
                if (n <= 0) break
                md.update(buf, 0, n)
            }
        }
        return md.digest().joinToString("") { "%02x".format(it) }
    }

    private fun checkHttp(urlStr: String): Boolean = try {
        val conn = URL(urlStr).openConnection() as HttpURLConnection
        conn.connectTimeout = 4_000
        conn.readTimeout = 4_000
        val ok = conn.responseCode == 200
        conn.disconnect()
        ok
    } catch (_: Exception) {
        false
    }
}
