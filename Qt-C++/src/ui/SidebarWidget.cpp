#include "ui/SidebarWidget.h"

#include "core/AppJson.h"

#include <QAction>
#include <QApplication>
#include <QClipboard>
#include <QHBoxLayout>
#include <QJsonObject>
#include <QJsonValue>
#include <QKeySequence>
#include <QMenu>
#include <QPushButton>
#include <QScrollArea>
#include <QStyle>
#include <QFontMetrics>
#include <QtGlobal>
#include <QVariant>
#include <QWidget>

namespace {

void enableAppCopyActions(QPushButton *button, const QString &name, const QString &pkgName, const QString &appId = {})
{
    const auto addCopyAction = [button](const QString &label, const QString &value) {
        auto *action = new QAction(label, button);
        QObject::connect(action, &QAction::triggered, button, [value]() {
            QApplication::clipboard()->setText(value);
        });
        button->addAction(action);
        return action;
    };
    auto *copyName = addCopyAction(QStringLiteral("复制应用名"), name);
    copyName->setShortcut(QKeySequence::Copy);
    copyName->setShortcutContext(Qt::WidgetShortcut);
    if (!pkgName.isEmpty()) {
        addCopyAction(QStringLiteral("复制包名"), pkgName);
    }
    if (!appId.isEmpty()) {
        addCopyAction(QStringLiteral("复制商店 ID"), appId);
    }
    button->setContextMenuPolicy(Qt::ActionsContextMenu);
}

QLabel *makeTaskLabel(const QString &text, QWidget *parent)
{
    auto *label = new QLabel(text, parent);
    label->setObjectName(QStringLiteral("TaskState"));
    label->setProperty("state", QStringLiteral("idle"));
    return label;
}

QString elidedSidebarText(const QWidget *widget, const QString &text, int width = 210)
{
    return widget->fontMetrics().elidedText(text.simplified(), Qt::ElideRight, width);
}

QString appRowText(const QWidget *widget, const QString &title, const QString &status)
{
    const QString statusText = status.trimmed();
    if (statusText.isEmpty()) {
        return elidedSidebarText(widget, title);
    }
    const int statusWidth = widget->fontMetrics().horizontalAdvance(statusText) + 18;
    const int titleWidth = qMax(90, 188 - statusWidth);
    return QStringLiteral("%1  %2").arg(
        widget->fontMetrics().elidedText(title.simplified(), Qt::ElideRight, titleWidth),
        statusText);
}

QString appIdentity(const QJsonObject &app)
{
    return app.value(QStringLiteral("app_id")).toString(app.value(QStringLiteral("id")).toString()).trimmed();
}

QString groupSelectedAppId(const QJsonObject &group)
{
    QString appId = group.value(QStringLiteral("selected_match_app_id")).toString().trimmed();
    if (!appId.isEmpty()) {
        return appId;
    }
    const QJsonArray matches = group.value(QStringLiteral("existing_matches")).toArray();
    if (matches.size() == 1) {
        appId = matches.first().toObject().value(QStringLiteral("app_id")).toString().trimmed();
    }
    return appId;
}

bool groupTargetsOnlineApp(const QJsonObject &group)
{
    return group.value(QStringLiteral("online_only")).toBool(false) || !groupSelectedAppId(group).isEmpty();
}

QString displayAppTitle(const QJsonObject &app)
{
    const QString appName = app.value(QStringLiteral("app_name")).toString().trimmed();
    const QString pkgName = app.value(QStringLiteral("pkg_name")).toString().trimmed();
    if (!appName.isEmpty()) {
        return appName;
    }
    if (!pkgName.isEmpty()) {
        return pkgName;
    }
    return QStringLiteral("未命名应用");
}

QString onlineAppSubtitle(const QJsonObject &app)
{
    const QString status = app.value(QStringLiteral("status_str")).toString().trimmed();
    if (!status.isEmpty()) {
        return status;
    }
    const QString code = app.value(QStringLiteral("status")).toString().trimmed();
    if (code == QStringLiteral("-99") || code == QStringLiteral("1")) {
        return QStringLiteral("草稿");
    }
    if (code == QStringLiteral("2")) {
        return QStringLiteral("审核中");
    }
    if (code == QStringLiteral("3")) {
        return QStringLiteral("已上架");
    }
    if (code == QStringLiteral("4")) {
        return QStringLiteral("已驳回");
    }
    if (code == QStringLiteral("5")) {
        return QStringLiteral("已下架");
    }
    if (code == QStringLiteral("101")) {
        return QStringLiteral("上架");
    }
    if (code == QStringLiteral("501")) {
        return QStringLiteral("推仓失败");
    }
    return QStringLiteral("状态未知");
}

} // namespace

SidebarWidget::SidebarWidget(QWidget *parent)
    : QFrame(parent)
{
    setObjectName(QStringLiteral("Sidebar"));
    setFixedWidth(282);
    buildUi();
}

void SidebarWidget::buildUi()
{
    auto *layout = new QVBoxLayout(this);
    layout->setContentsMargins(22, 22, 22, 16);
    layout->setSpacing(10);

    auto *brandRow = new QHBoxLayout();
    brandRow->setSpacing(10);
    auto *brandIcon = new QLabel(QStringLiteral("UT"), this);
    brandIcon->setObjectName(QStringLiteral("BrandIcon"));
    brandIcon->setAlignment(Qt::AlignCenter);
    brandIcon->setFixedSize(46, 46);
    auto *brandTitle = new QLabel(QStringLiteral("应用投递助手"), this);
    brandTitle->setObjectName(QStringLiteral("BrandTitle"));
    brandRow->addWidget(brandIcon);
    brandRow->addWidget(brandTitle, 1);
    layout->addLayout(brandRow);

    auto *myAppsButton = new QPushButton(style()->standardIcon(QStyle::SP_DirOpenIcon), QStringLiteral("我的应用"), this);
    myAppsButton->setObjectName(QStringLiteral("SidebarPrimary"));
    myAppsButton->setCursor(Qt::PointingHandCursor);
    connect(myAppsButton, &QPushButton::clicked, this, &SidebarWidget::refreshMyAppsRequested);
    layout->addWidget(myAppsButton);

    auto *appsScroll = new QScrollArea(this);
    appsScroll->setObjectName(QStringLiteral("FlatScroll"));
    appsScroll->setWidgetResizable(true);
    appsScroll->setHorizontalScrollBarPolicy(Qt::ScrollBarAlwaysOff);
    appsScroll->setVerticalScrollBarPolicy(Qt::ScrollBarAsNeeded);
    appsScroll->setMinimumHeight(220);
    auto *appsContainer = new QWidget(appsScroll);
    m_groupLayout = new QVBoxLayout(appsContainer);
    m_groupLayout->setContentsMargins(0, 0, 4, 0);
    m_groupLayout->setSpacing(5);
    m_groupLayout->setAlignment(Qt::AlignTop);
    appsScroll->setWidget(appsContainer);
    layout->addWidget(appsScroll, 1);

    auto *taskButton = new QPushButton(QStringLiteral("任务状态"), this);
    taskButton->setObjectName(QStringLiteral("SidebarPlain"));
    taskButton->setCheckable(true);
    layout->addWidget(taskButton);

    auto *taskCard = new QFrame(this);
    taskCard->setObjectName(QStringLiteral("TaskCard"));
    auto *taskLayout = new QVBoxLayout(taskCard);
    taskLayout->setContentsMargins(12, 10, 12, 10);
    taskLayout->setSpacing(7);
    m_loginTaskLabel = makeTaskLabel(QStringLiteral("登录  ·  等待"), taskCard);
    m_parseTaskLabel = makeTaskLabel(QStringLiteral("解析  ·  等待"), taskCard);
    m_captureTaskLabel = makeTaskLabel(QStringLiteral("截图  ·  等待"), taskCard);
    m_submitTaskLabel = makeTaskLabel(QStringLiteral("提交  ·  等待"), taskCard);
    taskLayout->addWidget(m_loginTaskLabel);
    taskLayout->addWidget(m_parseTaskLabel);
    taskLayout->addWidget(m_captureTaskLabel);
    taskLayout->addWidget(m_submitTaskLabel);
    layout->addWidget(taskCard);
    taskCard->hide();
    connect(taskButton, &QPushButton::toggled, taskCard, &QFrame::setVisible);

    auto *settingsButton = new QPushButton(QStringLiteral("偏好设置"), this);
    settingsButton->setObjectName(QStringLiteral("SidebarPlain"));
    settingsButton->setCursor(Qt::PointingHandCursor);
    settingsButton->setCheckable(true);
    auto *settingsArrow = new QLabel(QStringLiteral("›"), settingsButton);
    settingsArrow->setObjectName(QStringLiteral("SettingsArrow"));
    settingsArrow->setAttribute(Qt::WA_TransparentForMouseEvents);
    auto *arrowLayout = new QHBoxLayout(settingsButton);
    arrowLayout->setContentsMargins(0, 0, 12, 0);
    arrowLayout->addStretch();
    arrowLayout->addWidget(settingsArrow);

    auto *settingsMenu = new QMenu(settingsButton);
    settingsMenu->setObjectName(QStringLiteral("SettingsMenu"));
    auto *systemLineSettings = settingsMenu->addAction(QStringLiteral("系统线与版本"));
    auto *mcpSettings = settingsMenu->addAction(QStringLiteral("MCP 设置"));
    connect(systemLineSettings, &QAction::triggered, this, &SidebarWidget::settingsRequested);
    connect(mcpSettings, &QAction::triggered, this, &SidebarWidget::mcpSettingsRequested);
    connect(settingsButton, &QPushButton::clicked, settingsMenu, [this, settingsButton, settingsMenu](bool checked) {
        if (checked) {
            settingsMenu->popup(mapToGlobal(QPoint(width() + 8, settingsButton->geometry().top())));
        } else {
            settingsMenu->hide();
        }
    });
    connect(settingsMenu, &QMenu::aboutToHide, settingsButton, [settingsButton]() {
        settingsButton->setChecked(false);
    });
    layout->addWidget(settingsButton);

    auto *userCard = new QFrame(this);
    userCard->setObjectName(QStringLiteral("UserCard"));
    auto *userLayout = new QHBoxLayout(userCard);
    userLayout->setContentsMargins(12, 10, 12, 10);
    userLayout->setSpacing(10);

    auto *avatar = new QLabel(QStringLiteral("U"), userCard);
    avatar->setObjectName(QStringLiteral("Avatar"));
    avatar->setAlignment(Qt::AlignCenter);
    avatar->setFixedSize(40, 40);
    userLayout->addWidget(avatar);

    auto *textLayout = new QVBoxLayout();
    textLayout->setContentsMargins(0, 0, 0, 0);
    textLayout->setSpacing(4);
    m_userNameLabel = new QLabel(QStringLiteral("未登录"), userCard);
    m_userNameLabel->setObjectName(QStringLiteral("UserName"));
    m_loginStateLabel = new QLabel(QStringLiteral("等待登录"), userCard);
    m_loginStateLabel->setObjectName(QStringLiteral("LoginState"));
    textLayout->addWidget(m_userNameLabel);
    textLayout->addWidget(m_loginStateLabel);
    userLayout->addLayout(textLayout, 1);

    m_loginButton = new QPushButton(QStringLiteral("登录"), userCard);
    m_loginButton->setObjectName(QStringLiteral("MiniButton"));
    m_loginButton->setCursor(Qt::PointingHandCursor);
    connect(m_loginButton, &QPushButton::clicked, this, [this]() {
        if (m_loggedIn) {
            emit logoutRequested();
            return;
        }
        emit loginRequested();
    });
    userLayout->addWidget(m_loginButton);
    layout->addWidget(userCard);

    renderGroups();
}

void SidebarWidget::setGroups(const QJsonArray &groups, const QString &currentKey)
{
    m_groups = groups;
    m_currentKey = currentKey;
    renderGroups();
}

void SidebarWidget::setOnlineApps(const QJsonArray &apps, int total, bool loading, const QString &message)
{
    m_onlineApps = apps;
    m_onlineAppTotal = total;
    m_onlineAppsLoading = loading;
    m_onlineAppsMessage = message;
    renderGroups();
}

void SidebarWidget::setLoginState(bool loggedIn, const QString &accountLabel)
{
    m_loggedIn = loggedIn;
    m_userNameLabel->setText(loggedIn ? accountLabel : QStringLiteral("未登录"));
    m_loginStateLabel->setText(loggedIn ? QStringLiteral("登录成功（Cookie 有效）") : QStringLiteral("输入账号密码或扫码登录"));
    m_loginButton->setText(loggedIn ? QStringLiteral("登出") : QStringLiteral("登录"));
    setTaskState(QStringLiteral("login"), loggedIn ? QStringLiteral("done") : QStringLiteral("idle"), loggedIn ? QStringLiteral("会话有效") : QStringLiteral("等待凭据"));
}

void SidebarWidget::clearCurrentSelection()
{
    m_currentKey.clear();
    m_selectedOnlineAppId.clear();
    renderGroups();
}

void SidebarWidget::setTaskState(const QString &taskKey, const QString &state, const QString &detail)
{
    QLabel *label = taskLabelForKey(taskKey);
    if (label == nullptr) {
        return;
    }

    const QString title = taskTitle(taskKey);
    const QString stateText = taskStateText(state);
    label->setText(detail.isEmpty()
                       ? QStringLiteral("%1  ·  %2").arg(title, stateText)
                       : QStringLiteral("%1  ·  %2  ·  %3").arg(title, stateText, detail));
    label->setProperty("state", state);
    label->style()->unpolish(label);
    label->style()->polish(label);
    label->update();
}

void SidebarWidget::renderGroups()
{
    while (QLayoutItem *item = m_groupLayout->takeAt(0)) {
        if (QWidget *widget = item->widget()) {
            widget->deleteLater();
        }
        delete item;
    }

    QJsonObject currentGroup;
    QString activeOnlineAppId = m_selectedOnlineAppId;

    if (!m_groups.isEmpty()) {
        for (const QJsonValue &value : m_groups) {
            const QJsonObject candidate = value.toObject();
            if (candidate.value(QStringLiteral("key")).toString() == m_currentKey) {
                currentGroup = candidate;
                break;
            }
        }
        if (currentGroup.isEmpty()) {
            currentGroup = m_groups.first().toObject();
        }

        const QString groupAppId = groupSelectedAppId(currentGroup);
        if (!groupAppId.isEmpty()) {
            activeOnlineAppId = groupAppId;
        }

        const QString key = currentGroup.value(QStringLiteral("key")).toString();
        const QString arches = AppJson::displayArches(currentGroup);
        const QString status = currentGroup.value(QStringLiteral("status_str")).toString().trimmed();
        const QString subtitle = status.isEmpty() ? arches : status;
        if (!groupTargetsOnlineApp(currentGroup)) {
            const QString title = AppJson::displayName(currentGroup);
            auto *button = new QPushButton(
                elidedSidebarText(this, QStringLiteral("%1  %2").arg(title, subtitle)),
                this);
            button->setProperty("class", QStringLiteral("AppRow"));
            button->setCheckable(true);
            button->setChecked(true);
            button->setCursor(Qt::PointingHandCursor);
            button->setMinimumHeight(36);
            enableAppCopyActions(button, title, AppJson::stringValue(currentGroup, QStringLiteral("pkg_name")));
            connect(button, &QPushButton::clicked, this, [this, key]() {
                emit groupSelected(key);
            });
            m_groupLayout->addWidget(button);
        }
    }

    bool renderedActiveOnlineApp = false;
    if (m_onlineApps.isEmpty()) {
        if (m_onlineAppsLoading) {
            m_groupLayout->addWidget(makeSidebarHint(QStringLiteral("正在加载我的应用..."), this));
        } else if (!m_onlineAppsMessage.isEmpty()) {
            m_groupLayout->addWidget(makeSidebarHint(m_onlineAppsMessage, this));
        } else if (!m_loggedIn) {
            m_groupLayout->addWidget(makeSidebarHint(QStringLiteral("登录后同步我的应用"), this));
        } else {
            m_groupLayout->addWidget(makeSidebarHint(QStringLiteral("暂无我的应用"), this));
        }
    } else {
        const int visibleCount = m_onlineApps.size();
        for (int index = 0; index < visibleCount; ++index) {
            const QJsonObject app = m_onlineApps.at(index).toObject();
            const QString appId = appIdentity(app);
            const QString storeId = AppJson::stringValue(app, QStringLiteral("app_id"));
            const QString pkgName = app.value(QStringLiteral("pkg_name")).toString().trimmed();
            const QString subtitle = onlineAppSubtitle(app);
            const QString title = displayAppTitle(app);
            auto *button = new QPushButton(appRowText(this, title, subtitle), this);
            button->setProperty("class", QStringLiteral("OnlineAppRow"));
            button->setCheckable(true);
            const bool checked = !appId.isEmpty() && appId == activeOnlineAppId;
            button->setChecked(checked);
            renderedActiveOnlineApp = renderedActiveOnlineApp || checked;
            button->setCursor(Qt::PointingHandCursor);
            button->setMinimumHeight(30);
            button->setToolTip(QStringLiteral("%1\n%2\n状态：%3\napp_id: %4")
                                   .arg(title, pkgName, subtitle, storeId));
            enableAppCopyActions(button, title, pkgName, storeId);
            addUpdateHistoryAction(button, storeId, title);
            const QString detailId = AppJson::stringValue(app, QStringLiteral("detail_id"), app.value(QStringLiteral("id")).toString());
            if (app.value(QStringLiteral("status")).toString() == QStringLiteral("-99") && !detailId.isEmpty()) {
                auto *deleteDraft = new QAction(QStringLiteral("删除草稿"), button);
                connect(deleteDraft, &QAction::triggered, this, [this, detailId, title]() {
                    emit draftDeleteRequested(detailId, title);
                });
                button->addAction(deleteDraft);
            }
            if (app.value(QStringLiteral("can_withdraw_review")).toBool() && !detailId.isEmpty()) {
                auto *withdrawReview = new QAction(QStringLiteral("撤回审核"), button);
                connect(withdrawReview, &QAction::triggered, this, [this, detailId, title]() {
                    emit reviewWithdrawRequested(detailId, title);
                });
                button->addAction(withdrawReview);
            }
            connect(button, &QPushButton::clicked, this, [this, app, appId]() {
                m_selectedOnlineAppId = appId;
                renderGroups();
                emit onlineAppSelected(app);
            });
            m_groupLayout->addWidget(button);
        }
        if (!activeOnlineAppId.isEmpty() && !renderedActiveOnlineApp && !currentGroup.isEmpty()) {
            const QString title = AppJson::displayName(currentGroup);
            const QString subtitle = currentGroup.value(QStringLiteral("status_str")).toString(QStringLiteral("已选择")).trimmed();
            auto *button = new QPushButton(appRowText(this, title, subtitle), this);
            button->setProperty("class", QStringLiteral("OnlineAppRow"));
            button->setCheckable(true);
            button->setChecked(true);
            button->setCursor(Qt::PointingHandCursor);
            enableAppCopyActions(button, title, AppJson::stringValue(currentGroup, QStringLiteral("pkg_name")),
                                 groupSelectedAppId(currentGroup));
            addUpdateHistoryAction(button, activeOnlineAppId, title);
            connect(button, &QPushButton::clicked, this, [this, key = currentGroup.value(QStringLiteral("key")).toString()]() {
                emit groupSelected(key);
            });
            m_groupLayout->insertWidget(0, button);
        }
        if (m_onlineAppsLoading) {
            m_groupLayout->addWidget(makeSidebarHint(QStringLiteral("正在加载更多..."), this));
        } else if (!m_onlineAppsMessage.isEmpty()) {
            m_groupLayout->addWidget(makeSidebarHint(m_onlineAppsMessage, this));
        } else if (m_onlineAppTotal > m_onlineApps.size()) {
            auto *moreButton = new QPushButton(QStringLiteral("加载更多  %1/%2").arg(m_onlineApps.size()).arg(m_onlineAppTotal), this);
            moreButton->setObjectName(QStringLiteral("SidebarPlain"));
            moreButton->setCursor(Qt::PointingHandCursor);
            connect(moreButton, &QPushButton::clicked, this, &SidebarWidget::loadMoreMyAppsRequested);
            m_groupLayout->addWidget(moreButton);
        }
    }
}

void SidebarWidget::addUpdateHistoryAction(QPushButton *button, const QString &appId, const QString &appName)
{
    if (appId.isEmpty()) {
        return;
    }
    auto *action = new QAction(QStringLiteral("更新记录"), button);
    connect(action, &QAction::triggered, this, [this, appId, appName]() {
        emit updateHistoryRequested(appId, appName);
    });
    button->addAction(action);
}

QLabel *SidebarWidget::taskLabelForKey(const QString &taskKey) const
{
    if (taskKey == QStringLiteral("login")) {
        return m_loginTaskLabel;
    }
    if (taskKey == QStringLiteral("parse")) {
        return m_parseTaskLabel;
    }
    if (taskKey == QStringLiteral("capture")) {
        return m_captureTaskLabel;
    }
    if (taskKey == QStringLiteral("submit")) {
        return m_submitTaskLabel;
    }
    return nullptr;
}

QString SidebarWidget::taskTitle(const QString &taskKey)
{
    if (taskKey == QStringLiteral("login")) {
        return QStringLiteral("登录");
    }
    if (taskKey == QStringLiteral("parse")) {
        return QStringLiteral("解析");
    }
    if (taskKey == QStringLiteral("capture")) {
        return QStringLiteral("截图");
    }
    if (taskKey == QStringLiteral("submit")) {
        return QStringLiteral("提交");
    }
    return taskKey;
}

QString SidebarWidget::taskStateText(const QString &state)
{
    if (state == QStringLiteral("running")) {
        return QStringLiteral("进行中");
    }
    if (state == QStringLiteral("done")) {
        return QStringLiteral("完成");
    }
    if (state == QStringLiteral("failed")) {
        return QStringLiteral("失败");
    }
    return QStringLiteral("等待");
}

QLabel *SidebarWidget::makeSidebarHint(const QString &text, QWidget *parent)
{
    auto *label = new QLabel(text, parent);
    label->setObjectName(QStringLiteral("SidebarHint"));
    label->setWordWrap(true);
    return label;
}

QLabel *SidebarWidget::makeSidebarSubsection(const QString &text, QWidget *parent)
{
    auto *label = new QLabel(text, parent);
    label->setObjectName(QStringLiteral("SidebarSubsection"));
    return label;
}
