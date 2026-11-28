#pragma once

#include <QJsonObject>
#include <QMainWindow>
#include <QStringList>

class QCheckBox;
class QComboBox;
class QFrame;
class QLabel;
class QLineEdit;
class QPlainTextEdit;
class QProcess;
class QProgressBar;
class QPushButton;
class QWidget;

class MainWindow : public QMainWindow {
    Q_OBJECT
public:
    explicit MainWindow(const QString &mockInspectPath = QString(), QWidget *parent = nullptr);
    bool smokeTestReady() const;

private slots:
    void refreshState();
    void openKdeShortcutSettings();
    void copyMissingCommand();
    void applyConfigOnly();
    void startInstallOrUpdate();
    void startUninstall();
    void browseSpeechModel();
    void browseEditorModel();
    void resetModelPaths();
    void resetEditorPrompt();
    void showAbout();

private:
    QStringList findBackendCommand() const;
    void loadFromJson(const QJsonObject &obj);
    QJsonObject buildPayload() const;
    void setBusy(bool busy, const QString &message = QString());

    QString mockInspectPath_;
    QJsonObject lastState_;
    QString defaultEditorPrompt_;
    bool loaded_ = false;

    QFrame *updateBanner_ = nullptr;
    QLabel *updateLabel_ = nullptr;
    QPushButton *updateBtn_ = nullptr;

    QFrame *gpuCard_ = nullptr;
    QLabel *gpuLabel_ = nullptr;
    QLabel *statusSummaryLabel_ = nullptr;
    QWidget *missingPkgRow_ = nullptr;
    QLabel *missingPkgLabel_ = nullptr;
    QPushButton *copyPkgBtn_ = nullptr;
    QPushButton *refreshBtn_ = nullptr;

    QPushButton *openKdeKeysBtn_ = nullptr;

    QComboBox *languageCombo_ = nullptr;
    QCheckBox *quietOsdCheck_ = nullptr;
    QCheckBox *integrateCheck_ = nullptr;
    QCheckBox *advancedToggle_ = nullptr;
    QWidget *advancedPanel_ = nullptr;
    QLineEdit *speechModelEdit_ = nullptr;
    QLineEdit *editorModelEdit_ = nullptr;
    QCheckBox *promptToggle_ = nullptr;
    QWidget *promptPanel_ = nullptr;
    QPlainTextEdit *editorPromptEdit_ = nullptr;

    QProgressBar *progressBar_ = nullptr;
    QLabel *progressLabel_ = nullptr;
    QPushButton *installBtn_ = nullptr;
    QPushButton *applyBtn_ = nullptr;
    QPushButton *uninstallBtn_ = nullptr;

    QProcess *activeProc_ = nullptr;
};
