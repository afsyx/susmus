#include "mainwindow.h"

#include <QApplication>
#include <QIcon>
#include <QStringList>

int main(int argc, char *argv[]) {
    QApplication app(argc, argv);
    app.setApplicationName(QStringLiteral("Susmus"));
    app.setDesktopFileName(QStringLiteral("susmus"));
    app.setWindowIcon(QIcon(QStringLiteral(":/susmus.svg")));

    bool smokeTest = false;
    QString mockInspectPath;
    const QStringList args = app.arguments();
    for (int i = 1; i < args.size(); ++i) {
        if (args[i] == QStringLiteral("--smoke-test")) {
            smokeTest = true;
        } else if (args[i] == QStringLiteral("--mock-inspect") && i + 1 < args.size()) {
            mockInspectPath = args[++i];
        }
    }

    MainWindow window(mockInspectPath);
    if (smokeTest) {
        return window.smokeTestReady() ? 0 : 1;
    }
    window.show();
    return app.exec();
}
