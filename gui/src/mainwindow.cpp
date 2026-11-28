#include "mainwindow.h"

#include <QApplication>
#include <QCheckBox>
#include <QClipboard>
#include <QComboBox>
#include <QCoreApplication>
#include <QDir>
#include <QFile>
#include <QFileDialog>
#include <QFileInfo>
#include <QFormLayout>
#include <QFrame>
#include <QGroupBox>
#include <QHBoxLayout>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLabel>
#include <QLineEdit>
#include <QMessageBox>
#include <QPlainTextEdit>
#include <QProcess>
#include <QProgressBar>
#include <QPushButton>
#include <QStandardPaths>
#include <QVBoxLayout>

MainWindow::MainWindow(const QString &mockInspectPath, QWidget *parent)
    : QMainWindow(parent), mockInspectPath_(mockInspectPath) {
    setWindowTitle(tr("Susmus — Yerel Sesle Yazma"));
    setWindowIcon(QIcon(QStringLiteral(":/susmus.svg")));
    resize(560, 560);
    setMinimumSize(500, 520);

    auto *central = new QWidget(this);
    auto *root = new QVBoxLayout(central);
    root->setContentsMargins(14, 14, 14, 14);
    root->setSpacing(10);
    setCentralWidget(central);

    // 1. Update Banner (shown only when a newer AppImage/version runs)
    updateBanner_ = new QFrame(central);
    updateBanner_->setFrameShape(QFrame::StyledPanel);
    updateBanner_->setStyleSheet(
        QStringLiteral("QFrame { background-color: rgba(45, 130, 220, 0.14); border: 1px solid rgba(45, 130, 220, 0.45); border-radius: 6px; }"));
    auto *updateLayout = new QHBoxLayout(updateBanner_);
    updateLayout->setContentsMargins(10, 8, 10, 8);
    updateLabel_ = new QLabel(updateBanner_);
    updateLabel_->setWordWrap(true);
    updateBtn_ = new QPushButton(tr("Şimdi Güncelle"), updateBanner_);
    connect(updateBtn_, &QPushButton::clicked, this, &MainWindow::startInstallOrUpdate);
    updateLayout->addWidget(updateLabel_, 1);
    updateLayout->addWidget(updateBtn_);
    updateBanner_->setVisible(false);
    root->addWidget(updateBanner_);

    // 2. GPU & System Card
    gpuCard_ = new QFrame(central);
    gpuCard_->setFrameShape(QFrame::StyledPanel);
    auto *gpuLayout = new QVBoxLayout(gpuCard_);
    gpuLayout->setContentsMargins(10, 8, 10, 8);
    gpuLayout->setSpacing(6);

    auto *gpuTop = new QHBoxLayout();
    gpuLabel_ = new QLabel(tr("Sistem inceleniyor…"), gpuCard_);
    gpuLabel_->setWordWrap(true);
    statusSummaryLabel_ = new QLabel(gpuCard_);
    statusSummaryLabel_->setAlignment(Qt::AlignRight | Qt::AlignVCenter);
    refreshBtn_ = new QPushButton(tr("Yenile"), gpuCard_);
    refreshBtn_->setFixedWidth(78);
    connect(refreshBtn_, &QPushButton::clicked, this, &MainWindow::refreshState);
    gpuTop->addWidget(gpuLabel_, 1);
    gpuTop->addWidget(statusSummaryLabel_);
    gpuTop->addWidget(refreshBtn_);
    gpuLayout->addLayout(gpuTop);

    missingPkgRow_ = new QWidget(gpuCard_);
    auto *pkgLayout = new QHBoxLayout(missingPkgRow_);
    pkgLayout->setContentsMargins(0, 0, 0, 0);
    missingPkgLabel_ = new QLabel(missingPkgRow_);
    missingPkgLabel_->setWordWrap(true);
    missingPkgLabel_->setTextInteractionFlags(Qt::TextSelectableByMouse);
    copyPkgBtn_ = new QPushButton(tr("Komutu Kopyala"), missingPkgRow_);
    connect(copyPkgBtn_, &QPushButton::clicked, this, &MainWindow::copyMissingCommand);
    pkgLayout->addWidget(missingPkgLabel_, 1);
    pkgLayout->addWidget(copyPkgBtn_);
    missingPkgRow_->setVisible(false);
    gpuLayout->addWidget(missingPkgRow_);
    root->addWidget(gpuCard_);

    // 3. KDE Plasma Shortcuts Summary & Direct Settings Link
    auto *shortcutGroup = new QGroupBox(tr("Kısayollar (KDE Plasma)"), central);
    auto *scLayout = new QVBoxLayout(shortcutGroup);
    scLayout->setSpacing(8);

    auto *scSummary = new QLabel(
        tr("• <b>Kaydı başlat / bitir:</b> Meta+Space <i>(Öntanımlı)</i><br>"
           "• <b>Kaydı iptal et:</b> Meta+Shift+Space <i>(Öntanımlı)</i><br>"
           "• <b>Bas-konuş (basılı tut):</b> <i>Öntanımlı yok</i> (KDE Kısayollar'dan ekleyebilirsiniz)<br><br>"
           "Öntanımlı tuşları kutucukla devre dışı bırakmak veya yeni tuşlar eklemek için "
           "KDE Sistem Ayarları → Klavye → Kısayollar → <b>Susmus</b> bölümünü kullanın."),
        shortcutGroup);
    scSummary->setWordWrap(true);
    scSummary->setMinimumHeight(92);
    scLayout->addWidget(scSummary);

    auto *scBtnRow = new QHBoxLayout();
    openKdeKeysBtn_ = new QPushButton(tr("KDE Kısayol Ayarlarını Aç"), shortcutGroup);
    connect(openKdeKeysBtn_, &QPushButton::clicked, this, &MainWindow::openKdeShortcutSettings);
    scBtnRow->addWidget(openKdeKeysBtn_);
    scBtnRow->addStretch(1);
    scLayout->addLayout(scBtnRow);
    root->addWidget(shortcutGroup);

    // 4. Options Group
    auto *optGroup = new QGroupBox(tr("Seçenekler"), central);
    auto *optLayout = new QVBoxLayout(optGroup);
    optLayout->setSpacing(6);

    auto *langRow = new QHBoxLayout();
    langRow->addWidget(new QLabel(tr("Konuşma dili:"), optGroup));
    languageCombo_ = new QComboBox(optGroup);
    languageCombo_->setEditable(true);
    const QList<QPair<QString, QString>> langs = {
        {tr("Türkçe (tr)"), QStringLiteral("tr")},
        {tr("English (en)"), QStringLiteral("en")},
        {tr("Deutsch (de)"), QStringLiteral("de")},
        {tr("Español (es)"), QStringLiteral("es")},
        {tr("Italiano (it)"), QStringLiteral("it")},
        {tr("Português (pt)"), QStringLiteral("pt")},
        {tr("Nederlands (nl)"), QStringLiteral("nl")},
        {tr("Polski (pl)"), QStringLiteral("pl")},
        {tr("Русский (ru)"), QStringLiteral("ru")},
        {tr("العربية (ar)"), QStringLiteral("ar")},
        {tr("日本語 (ja)"), QStringLiteral("ja")},
        {tr("한국어 (ko)"), QStringLiteral("ko")},
        {tr("中文 (zh)"), QStringLiteral("zh")},
    };
    for (const auto &pair : langs) {
        languageCombo_->addItem(pair.first, pair.second);
    }
    languageCombo_->setFixedWidth(180);
    langRow->addWidget(languageCombo_);
    langRow->addStretch(1);
    optLayout->addLayout(langRow);

    quietOsdCheck_ = new QCheckBox(tr("Diktede KDE ses göstergelerini (OSD) gizle"), optGroup);
    optLayout->addWidget(quietOsdCheck_);

    integrateCheck_ = new QCheckBox(tr("AppImage'i sisteme entegre et (uygulama menüsü + yerel kopya)"), optGroup);
    integrateCheck_->setChecked(true);
    optLayout->addWidget(integrateCheck_);

    advancedToggle_ = new QCheckBox(tr("Gelişmiş: Özel model yolları"), optGroup);
    optLayout->addWidget(advancedToggle_);

    advancedPanel_ = new QWidget(optGroup);
    auto *advForm = new QFormLayout(advancedPanel_);
    advForm->setContentsMargins(16, 2, 0, 2);

    auto *speechRow = new QHBoxLayout();
    speechModelEdit_ = new QLineEdit(advancedPanel_);
    auto *speechBrowse = new QPushButton(tr("Seç…"), advancedPanel_);
    connect(speechBrowse, &QPushButton::clicked, this, &MainWindow::browseSpeechModel);
    speechRow->addWidget(speechModelEdit_, 1);
    speechRow->addWidget(speechBrowse);

    auto *editorRow = new QHBoxLayout();
    editorModelEdit_ = new QLineEdit(advancedPanel_);
    auto *editorBrowse = new QPushButton(tr("Seç…"), advancedPanel_);
    auto *resetModelsBtn = new QPushButton(tr("Varsayılan"), advancedPanel_);
    connect(editorBrowse, &QPushButton::clicked, this, &MainWindow::browseEditorModel);
    connect(resetModelsBtn, &QPushButton::clicked, this, &MainWindow::resetModelPaths);
    editorRow->addWidget(editorModelEdit_, 1);
    editorRow->addWidget(editorBrowse);
    editorRow->addWidget(resetModelsBtn);

    advForm->addRow(tr("Konuşma (Whisper):"), speechRow);
    advForm->addRow(tr("Düzenleme (GGUF):"), editorRow);
    advancedPanel_->setVisible(false);
    connect(advancedToggle_, &QCheckBox::toggled, advancedPanel_, &QWidget::setVisible);
    optLayout->addWidget(advancedPanel_);

    promptToggle_ = new QCheckBox(tr("Düzenleyici sistem prompt'unu özelleştir"), optGroup);
    optLayout->addWidget(promptToggle_);

    promptPanel_ = new QWidget(optGroup);
    auto *promptLayout = new QVBoxLayout(promptPanel_);
    promptLayout->setContentsMargins(16, 2, 0, 2);
    promptLayout->setSpacing(4);
    editorPromptEdit_ = new QPlainTextEdit(promptPanel_);
    editorPromptEdit_->setFixedHeight(92);
    auto *promptBtnRow = new QHBoxLayout();
    auto *resetPromptBtn = new QPushButton(tr("Varsayılan Prompt'a Dön"), promptPanel_);
    connect(resetPromptBtn, &QPushButton::clicked, this, &MainWindow::resetEditorPrompt);
    promptBtnRow->addStretch(1);
    promptBtnRow->addWidget(resetPromptBtn);
    promptLayout->addWidget(editorPromptEdit_);
    promptLayout->addLayout(promptBtnRow);
    promptPanel_->setVisible(false);
    connect(promptToggle_, &QCheckBox::toggled, promptPanel_, &QWidget::setVisible);
    optLayout->addWidget(promptPanel_);
    root->addWidget(optGroup);
    root->addStretch(1);

    // 5. Progress & Bottom Action Bar
    progressBar_ = new QProgressBar(central);
    progressBar_->setRange(0, 100);
    progressBar_->setVisible(false);
    progressLabel_ = new QLabel(central);
    progressLabel_->setWordWrap(true);
    progressLabel_->setVisible(false);
    root->addWidget(progressBar_);
    root->addWidget(progressLabel_);

    auto *actions = new QHBoxLayout();
    auto *aboutBtn = new QPushButton(tr("Hakkında"), central);
    uninstallBtn_ = new QPushButton(tr("Kaldır"), central);
    applyBtn_ = new QPushButton(tr("Ayarları Uygula"), central);
    installBtn_ = new QPushButton(tr("Kur ve Başlat"), central);
    installBtn_->setDefault(true);

    connect(aboutBtn, &QPushButton::clicked, this, &MainWindow::showAbout);
    connect(uninstallBtn_, &QPushButton::clicked, this, &MainWindow::startUninstall);
    connect(applyBtn_, &QPushButton::clicked, this, &MainWindow::applyConfigOnly);
    connect(installBtn_, &QPushButton::clicked, this, &MainWindow::startInstallOrUpdate);

    actions->addWidget(aboutBtn);
    actions->addWidget(uninstallBtn_);
    actions->addStretch(1);
    actions->addWidget(applyBtn_);
    actions->addWidget(installBtn_);
    root->addLayout(actions);

    refreshState();
}

bool MainWindow::smokeTestReady() const {
    return loaded_;
}

QStringList MainWindow::findBackendCommand() const {
    const QString overrideCli = qEnvironmentVariable("SUSMUS_CLI");
    if (!overrideCli.isEmpty() && QFileInfo::exists(overrideCli)) {
        return {overrideCli};
    }
    const QString appdir = qEnvironmentVariable("APPDIR");
    if (!appdir.isEmpty()) {
        const QString apprun = appdir + QStringLiteral("/AppRun");
        if (QFileInfo::exists(apprun)) {
            return {apprun};
        }
    }
    const QString appDirPath = QCoreApplication::applicationDirPath();
    const QString bundledAppRun = QDir(appDirPath + QStringLiteral("/../..")).absoluteFilePath(QStringLiteral("AppRun"));
    if (QFileInfo::exists(bundledAppRun)) {
        return {bundledAppRun};
    }
    const QString repoCli = QDir::current().absoluteFilePath(QStringLiteral("susmus"));
    if (QFileInfo::exists(repoCli)) {
        return {repoCli};
    }
    const QString inPath = QStandardPaths::findExecutable(QStringLiteral("susmus"));
    if (!inPath.isEmpty()) {
        return {inPath};
    }
    return {QStringLiteral("python3"), QStringLiteral("-B"), QStringLiteral("-m"), QStringLiteral("susmus_app.runtime")};
}

void MainWindow::openKdeShortcutSettings() {
    if (!QStandardPaths::findExecutable(QStringLiteral("systemsettings")).isEmpty()) {
        if (QProcess::startDetached(QStringLiteral("systemsettings"), {QStringLiteral("kcm_keys")})) {
            return;
        }
    }
    if (!QStandardPaths::findExecutable(QStringLiteral("kcmshell6")).isEmpty()) {
        if (QProcess::startDetached(QStringLiteral("kcmshell6"), {QStringLiteral("kcm_keys")})) {
            return;
        }
    }
    QMessageBox::information(
        this, tr("KDE Kısayol Ayarları"),
        tr("Sistem Ayarları açılamadı. Lütfen Sistem Ayarları → Klavye → Kısayollar → Susmus yolunu elle açın."));
}

void MainWindow::refreshState() {
    if (!mockInspectPath_.isEmpty()) {
        QFile file(mockInspectPath_);
        if (file.open(QIODevice::ReadOnly)) {
            const auto doc = QJsonDocument::fromJson(file.readAll());
            if (doc.isObject()) {
                loadFromJson(doc.object());
                return;
            }
        }
    }

    QStringList cmd = findBackendCommand();
    const QString prog = cmd.takeFirst();
    cmd << QStringLiteral("inspect-json");

    QProcess proc;
    proc.start(prog, cmd);
    if (!proc.waitForFinished(8000) || proc.exitCode() != 0) {
        gpuLabel_->setText(tr("Sistem durumu okunamadı: %1").arg(QString::fromUtf8(proc.readAllStandardError())));
        return;
    }
    const auto doc = QJsonDocument::fromJson(proc.readAllStandardOutput());
    if (doc.isObject()) {
        loadFromJson(doc.object());
    }
}

void MainWindow::loadFromJson(const QJsonObject &obj) {
    lastState_ = obj;
    loaded_ = true;

    const QString runningVer = obj.value(QStringLiteral("running_version")).toString();
    const QString installedVer = obj.value(QStringLiteral("installed_version")).toString();
    const bool isInstalled = obj.value(QStringLiteral("is_installed")).toBool();
    const bool updateAvail = obj.value(QStringLiteral("update_available")).toBool();
    const bool fromAppImage = obj.value(QStringLiteral("running_from_appimage")).toBool();
    const bool serviceActive = obj.value(QStringLiteral("service_active")).toBool();
    const QString daemonStatus = obj.value(QStringLiteral("daemon_status")).toString();

    if (updateAvail) {
        updateLabel_->setText(
            tr("Yeni sürüm mevcut: v%1 (kurulu sürüm: v%2). Mevcut ayar ve modelleriniz korunarak güncellenebilir.")
                .arg(runningVer, installedVer));
        updateBanner_->setVisible(true);
    } else {
        updateBanner_->setVisible(false);
    }

    const QJsonObject gpu = obj.value(QStringLiteral("gpu")).toObject();
    const bool gpuCapable = gpu.value(QStringLiteral("capable")).toBool();
    const QString gpuName = gpu.value(QStringLiteral("name")).toString();
    const QString gpuBackend = gpu.value(QStringLiteral("backend")).toString().toUpper();
    const int vramMb = gpu.value(QStringLiteral("vram_mb")).toInt(0);

    if (gpuCapable) {
        QString vramText = vramMb > 0 ? QStringLiteral(" · %1 MB VRAM").arg(vramMb) : QString();
        gpuLabel_->setText(tr("GPU hazır: <b>%1</b> (%2%3)").arg(gpuName.toHtmlEscaped(), gpuBackend, vramText));
        gpuCard_->setStyleSheet(QString());
    } else {
        gpuLabel_->setText(
            tr("<b>Uyarı: GPU tespit edilemedi.</b> Bu proje GPU'su olmayan sistemler için fine-tune edilmemiştir."));
        gpuCard_->setStyleSheet(
            QStringLiteral("QFrame { background-color: rgba(210, 60, 50, 0.12); border: 1px solid rgba(210, 60, 50, 0.5); border-radius: 6px; }"));
    }

    if (isInstalled) {
        statusSummaryLabel_->setText(
            serviceActive ? tr("Servis: Etkin (%1)").arg(daemonStatus) : tr("Servis: Kapalı"));
    } else {
        statusSummaryLabel_->setText(tr("Kurulu değil · v%1").arg(runningVer));
    }

    const QJsonArray missingArr = obj.value(QStringLiteral("missing_packages")).toArray();
    if (!missingArr.isEmpty()) {
        QStringList pkgs;
        for (const auto &v : missingArr) pkgs << v.toString();
        missingPkgLabel_->setText(QStringLiteral("sudo pacman -S --needed ") + pkgs.join(QLatin1Char(' ')));
        missingPkgRow_->setVisible(true);
    } else {
        missingPkgRow_->setVisible(false);
    }

    const QJsonObject cfg = obj.value(QStringLiteral("config")).toObject();
    const QString langCode = cfg.value(QStringLiteral("language")).toString(QStringLiteral("tr"));
    const int langIdx = languageCombo_->findData(langCode);
    if (langIdx >= 0) {
        languageCombo_->setCurrentIndex(langIdx);
    } else {
        languageCombo_->setCurrentText(langCode);
    }
    quietOsdCheck_->setChecked(cfg.value(QStringLiteral("quiet_osd")).toString() == QStringLiteral("kde"));
    speechModelEdit_->setText(cfg.value(QStringLiteral("speech_model")).toString());
    editorModelEdit_->setText(cfg.value(QStringLiteral("editor_model")).toString());
    defaultEditorPrompt_ = obj.value(QStringLiteral("default_editor_prompt")).toString();
    const QString currentPrompt = cfg.value(QStringLiteral("editor_prompt")).toString(defaultEditorPrompt_);
    editorPromptEdit_->setPlainText(currentPrompt);

    integrateCheck_->setVisible(fromAppImage);

    applyBtn_->setVisible(isInstalled);
    uninstallBtn_->setVisible(isInstalled);
    installBtn_->setText(isInstalled ? (updateAvail ? tr("Güncelle") : tr("Yeniden Kur / Onar")) : tr("Kur ve Başlat"));
    installBtn_->setEnabled(gpuCapable && missingArr.isEmpty());
}

void MainWindow::copyMissingCommand() {
    QApplication::clipboard()->setText(missingPkgLabel_->text());
    progressLabel_->setText(tr("Pacman komutu panoya kopyalandı."));
    progressLabel_->setVisible(true);
}

QJsonObject MainWindow::buildPayload() const {
    QJsonObject obj;
    QString lang = languageCombo_->currentData().toString();
    if (lang.isEmpty() || languageCombo_->currentText() != languageCombo_->itemText(languageCombo_->currentIndex())) {
        lang = languageCombo_->currentText().trimmed();
    }
    obj.insert(QStringLiteral("language"), lang);
    obj.insert(QStringLiteral("quiet_osd"), quietOsdCheck_->isChecked() ? QStringLiteral("kde") : QStringLiteral("off"));
    obj.insert(QStringLiteral("speech_model"), speechModelEdit_->text().trimmed());
    obj.insert(QStringLiteral("editor_model"), editorModelEdit_->text().trimmed());
    obj.insert(QStringLiteral("editor_prompt"), editorPromptEdit_->toPlainText().trimmed());
    obj.insert(QStringLiteral("integrate_appimage"), integrateCheck_->isVisible() && integrateCheck_->isChecked());
    if (lastState_.contains(QStringLiteral("appimage_path")) && lastState_.value(QStringLiteral("appimage_path")).isString()) {
        obj.insert(QStringLiteral("appimage_path"), lastState_.value(QStringLiteral("appimage_path")).toString());
    }
    return obj;
}

void MainWindow::setBusy(bool busy, const QString &message) {
    installBtn_->setEnabled(!busy);
    applyBtn_->setEnabled(!busy);
    uninstallBtn_->setEnabled(!busy);
    refreshBtn_->setEnabled(!busy);
    updateBtn_->setEnabled(!busy);
    progressBar_->setVisible(busy);
    if (!message.isEmpty()) {
        progressLabel_->setText(message);
        progressLabel_->setVisible(true);
    }
}

void MainWindow::applyConfigOnly() {
    if (activeProc_) return;
    setBusy(true, tr("Ayarlar uygulanıyor…"));
    progressBar_->setRange(0, 0);

    QStringList cmd = findBackendCommand();
    const QString prog = cmd.takeFirst();
    cmd << QStringLiteral("apply-config");

    auto *proc = new QProcess(this);
    activeProc_ = proc;
    connect(proc, &QProcess::finished, this, [this, proc](int exitCode, QProcess::ExitStatus) {
        const QByteArray out = proc->readAllStandardOutput();
        proc->deleteLater();
        activeProc_ = nullptr;
        progressBar_->setRange(0, 100);
        setBusy(false);
        if (exitCode == 0) {
            progressLabel_->setText(tr("Ayarlar uygulandı."));
            progressLabel_->setVisible(true);
            refreshState();
        } else {
            const auto doc = QJsonDocument::fromJson(out);
            const QString err = doc.object().value(QStringLiteral("error")).toString(QString::fromUtf8(out));
            QMessageBox::critical(this, tr("Hata"), err);
        }
    });
    proc->start(prog, cmd);
    proc->write(QJsonDocument(buildPayload()).toJson(QJsonDocument::Compact));
    proc->closeWriteChannel();
}

void MainWindow::startInstallOrUpdate() {
    if (activeProc_) return;
    setBusy(true, tr("Kurulum başlatılıyor…"));
    progressBar_->setRange(0, 100);
    progressBar_->setValue(0);

    QStringList cmd = findBackendCommand();
    const QString prog = cmd.takeFirst();
    cmd << QStringLiteral("install-json");

    auto *proc = new QProcess(this);
    activeProc_ = proc;
    connect(proc, &QProcess::readyReadStandardOutput, this, [this, proc]() {
        while (proc->canReadLine()) {
            const QByteArray line = proc->readLine().trimmed();
            const auto doc = QJsonDocument::fromJson(line);
            if (!doc.isObject()) continue;
            const QJsonObject ev = doc.object();
            const QString type = ev.value(QStringLiteral("type")).toString();
            if (type == QStringLiteral("progress")) {
                progressBar_->setValue(ev.value(QStringLiteral("percent")).toInt());
                progressLabel_->setText(ev.value(QStringLiteral("message")).toString());
            } else if (type == QStringLiteral("error")) {
                progressLabel_->setText(ev.value(QStringLiteral("error")).toString());
            }
        }
    });
    connect(proc, &QProcess::finished, this, [this, proc](int exitCode, QProcess::ExitStatus) {
        const QString stderrText = QString::fromUtf8(proc->readAllStandardError());
        proc->deleteLater();
        activeProc_ = nullptr;
        setBusy(false);
        if (exitCode == 0) {
            progressLabel_->setText(tr("Kurulum ve servis başlatma tamamlandı."));
            progressLabel_->setVisible(true);
            refreshState();
        } else {
            QMessageBox::critical(this, tr("Kurulum Hatası"),
                                  progressLabel_->text().isEmpty() ? stderrText : progressLabel_->text());
        }
    });
    proc->start(prog, cmd);
    proc->write(QJsonDocument(buildPayload()).toJson(QJsonDocument::Compact));
    proc->closeWriteChannel();
}

void MainWindow::startUninstall() {
    if (activeProc_) return;
    const auto reply = QMessageBox::question(
        this, tr("Susmus'u Kaldır"),
        tr("Susmus dosyaları, kullanıcı servisi ve indirilen modeller kaldırılacak. Devam edilsin mi?"));
    if (reply != QMessageBox::Yes) return;

    setBusy(true, tr("Kaldırılıyor…"));
    progressBar_->setRange(0, 0);

    QStringList cmd = findBackendCommand();
    const QString prog = cmd.takeFirst();
    cmd << QStringLiteral("uninstall");

    auto *proc = new QProcess(this);
    activeProc_ = proc;
    connect(proc, &QProcess::finished, this, [this, proc](int exitCode, QProcess::ExitStatus) {
        const QString err = QString::fromUtf8(proc->readAllStandardError());
        proc->deleteLater();
        activeProc_ = nullptr;
        progressBar_->setRange(0, 100);
        setBusy(false);
        if (exitCode == 0) {
            progressLabel_->setText(tr("Susmus kaldırıldı."));
            progressLabel_->setVisible(true);
            refreshState();
        } else {
            QMessageBox::critical(this, tr("Kaldırma Hatası"), err);
        }
    });
    proc->start(prog, cmd);
}

void MainWindow::browseSpeechModel() {
    const QString path = QFileDialog::getOpenFileName(this, tr("Whisper Model Dosyası Seç"), QString(), tr("Model (*.bin *.gguf);;Tüm Dosyalar (*)"));
    if (!path.isEmpty()) speechModelEdit_->setText(path);
}

void MainWindow::browseEditorModel() {
    const QString path = QFileDialog::getOpenFileName(this, tr("Düzenleyici Model Dosyası Seç"), QString(), tr("GGUF (*.gguf);;Tüm Dosyalar (*)"));
    if (!path.isEmpty()) editorModelEdit_->setText(path);
}

void MainWindow::resetModelPaths() {
    const QString dataHome = qEnvironmentVariable("XDG_DATA_HOME", QDir::homePath() + QStringLiteral("/.local/share"));
    speechModelEdit_->setText(dataHome + QStringLiteral("/susmus/models/ggml-large-v3-turbo-q5_0.bin"));
    editorModelEdit_->setText(dataHome + QStringLiteral("/susmus/models/Qwen3-1.7B-Q4_K_M.gguf"));
}

void MainWindow::resetEditorPrompt() {
    if (!defaultEditorPrompt_.isEmpty()) {
        editorPromptEdit_->setPlainText(defaultEditorPrompt_);
    }
}

void MainWindow::showAbout() {
    const QString ver = lastState_.value(QStringLiteral("running_version")).toString(QStringLiteral("0.2.0"));
    QMessageBox::about(
        this,
        tr("Susmus Hakkında"),
        tr("<h3>Susmus v%1</h3>"
           "<p>Arch Linux ve KDE Plasma 6 (Wayland) için yerel, GPU hızlandırmalı sesle yazma aracı.</p>"
           "<p><b>Lisans ve Üçüncü Parti Bileşenler:</b><br>"
           "Susmus <b>AGPL-3.0-only</b> lisanslıdır. Yerel çıkarım için "
           "whisper.cpp (MIT), llama.cpp (MIT), Qwen3-1.7B (Apache-2.0) ve Qt6 Widgets (LGPL-3.0/GPL-3.0) kullanır.</p>"
           "<p><b>Sorumluluk Reddi:</b><br>"
           "• Bu bağımsız bir açık kaynak projesidir; KDE, PipeWire, Whisper veya Qwen projeleriyle resmi bir bağı yoktur.<br>"
           "• Yazılım AGPL-3.0-only kapsamında <b>\"OLDUĞU GİBİ\" (AS-IS)</b>, hiçbir garanti olmaksızın sunulur.<br>"
           "• Ses ve metin yalnızca yerel sisteminizde işlenir; uygulama root yetkisi kullanmaz, sistem ses varsayılanlarını kalıcı değiştirmez ve telemetri göndermez.</p>")
            .arg(ver.toHtmlEscaped()));
}
