DARK_STYLE = """
QWidget { color:#e7edf7; font-family:'Segoe UI'; font-size:14px; }
QMainWindow,QDialog {background:#171a1c;}
#sidebar {background:#202426; border-right:1px solid #293549;}
#panel {background:#202426; border-radius:10px;}
#title {font-size:30px;font-weight:700;}
#brand {font-size:20px;font-weight:700;}
#accent {color:#d2edb5;font-weight:600;}
#muted {color:#aabbd1;}
QListWidget {background:transparent;border:none;outline:none;}
QListWidget::item {border-radius:10px;padding:4px;}
QListWidget::item:hover {background:#202d41;}
QListWidget::item:selected {color:#f1ffe2;background:#343f31;border:1px solid #5c744a;}
QLineEdit,QComboBox,QAbstractItemView,QTextEdit,QPlainTextEdit {background:#161a1c;border:1px solid #393f40;border-radius:6px;padding:8px;selection-background-color:#336866;}
QLineEdit:focus,QComboBox:focus,QPushButton:focus {border:1px solid #a6dc69;}
QPushButton {background:#303638;border:1px solid #383f41;padding:10px 14px;border-radius:6px;font-weight:600;}
QPushButton:hover {background:#364d69;}
#playButton {background:#a6dc69;color:#0b2526;border:none;font-size:16px;padding:13px 22px;}
#playButton:hover {background:#96f4d6;}
#deleteButton {color:#ffabb5;background:transparent;border:none;}
#deleteButton:hover {background:#432735;}
QPushButton:disabled,#playButton:disabled,#deleteButton:disabled {background:#202c40;color:#8392a8;}
QSlider::groove:horizontal {height:6px;border-radius:3px;background:#35445d;}
QSlider::sub-page:horizontal {background:#a6dc69;border-radius:3px;}
QSlider::handle:horizontal {background:white;width:16px;margin:-5px 0;border-radius:6px;}
QProgressBar {background:#283951;border:none;border-radius:5px;height:10px;}
QProgressBar::chunk {background:#a6dc69;border-radius:5px;}

QTabWidget::pane {border:none;background:#171a1c;}
QTabBar::tab {background:#171a1c;color:#b1bbbf;padding:13px 26px;border-bottom:3px solid transparent;}
QTabBar::tab:selected {color:white;border-bottom-color:#a6dc69;}
QTabBar::tab:hover {background:#24292c;}
QTabBar::tab:disabled {color:#636769;}
#hero QLabel {color:white;}
#hero #title {font-size:36px;}
#hero #playButton {min-width:140px;}
QListWidget::item {padding:0px;}
#sidebar {border-right:1px solid #333839;}
#modBrowser #packTitle {font-size:22px;font-weight:650;color:#f5f7f5;}
#modBrowser #packInfo {font-size:13px;color:#aab5b9;}
#modBrowser QPushButton {padding:8px 12px;border-radius:7px;background:#282e30;border:1px solid #383e40;}
#modBrowser QPushButton:hover {background:#353e40;border-color:#485354;}
#modBrowser QPushButton:disabled {background:transparent;color:#81898c;border-color:transparent;}
#modBrowser QPushButton#section, #modBrowser QPushButton#subtle,
#modBrowser QPushButton#diagnose {background:transparent;border:1px solid transparent;color:#b8c2c6;}
#modBrowser QPushButton#section {padding:8px 13px;}
#modBrowser QPushButton#section:hover, #modBrowser QPushButton#subtle:hover,
#modBrowser QPushButton#diagnose:hover {background:#272e30;color:#ffffff;}
#modBrowser QPushButton#section:checked {background:#333c3e;color:#f6faf8;border:1px solid #455153;}
#modBrowser QPushButton#section:disabled, #modBrowser QPushButton#diagnose:disabled {color:#767f82;}
#modBrowser QPushButton#subtle {padding:4px 8px;font-size:13px;}
#modBrowser QPushButton#findMods, #modBrowser QPushButton#playButton {background:#a6dc69;color:#0b2526;padding:9px 18px;border:none;}
#modBrowser QPushButton#findMods:hover, #modBrowser QPushButton#playButton:hover {background:#96f4d6;}
#modBrowser QPushButton:focus {border:1px solid #a6dc69;}
#modBrowser QPushButton#removeMods {color:#ffb5a7;background:#392729;border:1px solid #5b3634;}
#modBrowser QPushButton#removeMods:hover {background:#572f2e;}
#modBrowser QPushButton#findMods:disabled {background:#29312c;color:#89968a;}
#modBrowser QLineEdit, #modBrowser QComboBox {padding:8px 10px;background:#202527;border-radius:7px;}
#modBrowser QComboBox {padding-right:17px;}
#modBrowser QComboBox::drop-down {width:23px;border:none;}
#modStack {background:#202426;border:1px solid #303638;border-radius:10px;padding:1px;}
#modList {background:transparent;border:none;outline:none;padding:0;}
#modBrowser QScrollBar:vertical {background:transparent;width:10px;margin:6px 2px;}
#modBrowser QScrollBar::handle:vertical {background:#50595d;border-radius:3px;min-height:26px;}
#modBrowser QScrollBar::handle:vertical:hover {background:#737e81;}
#modBrowser QScrollBar::add-line:vertical,#modBrowser QScrollBar::sub-line:vertical {height:0;}
#modBrowser QScrollBar::add-page:vertical,#modBrowser QScrollBar::sub-page:vertical {background:transparent;}
#modDetails {background:#202627;border:0;border-radius:8px;padding:12px;}
QMenu {background:#23292b;border:1px solid #414a4d;padding:5px;}
QMenu::item {padding:8px 22px 8px 28px;border-radius:4px;}
QMenu::item:selected {background:#394144;}
QMenu::item:disabled {color:#879194;}
QMenu::separator {background:#414a4d;height:1px;margin:5px 8px;}
QToolTip {color:#eaf1f1;background:#252c2e;border:1px solid #515e61;padding:5px;}
"""
