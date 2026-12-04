import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

ApplicationWindow {
    id: window
    visible: true
    width: 800
    height: 700
    title: "qt-pilot test app"

    property string currentPage: "main"
    // 0: the main fixtures (left/right columns); 1: the review fixtures page;
    // 2: items showing a masked field's content.
    property int fixture: 0

    // State the tests observe through `qt-pilot eval`.
    property int signInClicks: 0
    property int keepClicks: 0
    property int discardClicks: 0
    property int recordPage: 0          // 0: "Keep Recording", 1: "Discard Recording"
    property bool recording: false
    property int recordToggles: 0
    property bool transientActive: true
    property int transientClicks: 0
    property string lastDeleted: ""
    property int skipClicks: 0
    property string lastPatient: ""
    property int clippedClicks: 0
    property int beyondClicks: 0
    property int dialogClicks: 0
    property int loadLaterClicks: 0
    property string lastTapped: ""
    property string lastPicked: ""
    property int cardClicks: 0
    property int deleteAllClicks: 0
    property int wipeClicks: 0
    property int reportsClicks: 0
    property int lastDevice: -1
    property int coveredClicks: 0
    property int overlayClicks: 0
    property int underTipClicks: 0
    property int hideOnScrollClicks: 0
    property int underneathClicks: 0
    property int lastOpened: -1
    property string removed: ""
    property bool showKey: false        // keyField's echo mode: Normal when true
    property int savedKeyClicks: 0
    property int tapWrapTaps: 0
    property int cardWrapClicks: 0

    ListModel { id: rowModel }

    function scrollReuse(i) {
        reuseList.positionViewAtIndex(i, ListView.Beginning)
        return reuseList.contentY
    }

    function removeFirstRow() {
        rowModel.remove(0)
        return true
    }

    function rowsLeft() {
        var names = []
        for (var i = 0; i < rowModel.count; i++)
            names.push(rowModel.get(i).name)
        return names.join(",")
    }

    function navigateTo(page) {
        currentPage = page
    }

    function resetState() {
        currentPage = "main"
        fixture = 0
        deleteAllClicks = 0
        wipeClicks = 0
        reportsClicks = 0
        lastDevice = -1
        coveredClicks = 0
        overlayClicks = 0
        underTipClicks = 0
        hideOnScrollClicks = 0
        underneathClicks = 0
        tipPopup.close()
        lastOpened = -1
        rowModel.clear()
        rowModel.append({"name": "A"})
        rowModel.append({"name": "B"})
        rowModel.append({"name": "C"})
        removed = ""
        noEchoField.text = ""
        editEchoField.text = ""
        keyField.text = ""
        showKey = false
        savedKeyInput.text = "opensesame"
        savedKeyClicks = 0
        loginWrap.text = ""
        tapField.text = ""
        disabledField.text = ""
        cardField.text = ""
        vaultPopup.close()
        vaultField.text = ""
        tapWrapTaps = 0
        cardWrapClicks = 0
        reuseList.positionViewAtBeginning()
        hideOnScroll.contentY = 0
        hideOnScrollButton.visible = true
        settingsScroll.contentItem.contentY = 0
        deviceList.positionViewAtBeginning()
        signInClicks = 0
        keepClicks = 0
        discardClicks = 0
        recordPage = 0
        recording = false
        recordToggles = 0
        transientActive = true
        transientClicks = 0
        lastDeleted = ""
        skipClicks = 0
        lastPatient = ""
        clippedClicks = 0
        beyondClicks = 0
        dialogClicks = 0
        loadLaterClicks = 0
        lastTapped = ""
        lastPicked = ""
        cardClicks = 0
        loadTimer.stop()
        saveTimer.stop()
        loadedText.visible = false
        savingText.visible = true
        modal.close()
        usernameField.text = ""
        passwordField.text = ""
        formScroll.contentItem.contentY = 0
        patientList.positionViewAtBeginning()
        return true
    }

    function formScrollY() {
        return formScroll.contentItem.contentY
    }

    function patientListY() {
        return patientList.contentY
    }

    // What the masked fields hold and show (`eval` is never masked).
    function passwordText() {
        return passwordField.text
    }

    function editEchoDisplayText() {
        return editEchoField.displayText
    }

    // Set masked fields the tests cannot fill by ref (on a hidden page,
    // disabled, in a closed popup).
    function setPassword(text) {
        passwordField.text = text
        return true
    }

    function lockWith(text) {
        disabledField.text = text
        return true
    }

    function setVaultKey(text) {
        vaultField.text = text
        return true
    }

    // GUI-thread responsiveness probe: a 5 ms timer that records the
    // largest gap between its ticks while `measuring`.
    property bool measuring: false
    property int ticks: 0
    property int maxGap: 0
    property double lastTick: 0
    function startMeasuring() {
        ticks = 0
        maxGap = 0
        lastTick = Date.now()
        measuring = true
        return true
    }
    function stopMeasuring() {
        measuring = false
        return maxGap
    }
    Timer {
        interval: 5
        repeat: true
        running: window.measuring
        onTriggered: {
            var now = Date.now()
            window.maxGap = Math.max(window.maxGap, now - window.lastTick)
            window.lastTick = now
            window.ticks++
        }
    }

    // Busy-loops the GUI thread; the CLI's --timeout tests use it.
    function blockFor(ms) {
        var t0 = Date.now()
        while (Date.now() - t0 < ms) {}
        return ms
    }

    RowLayout {
        anchors.fill: parent
        anchors.margins: 20
        spacing: 20
        visible: window.fixture === 0

        // ---- Left column: the original form + ref-invalidation fixtures ----
        ColumnLayout {
            Layout.preferredWidth: 360
            Layout.fillHeight: true
            spacing: 8

            Text {
                text: "Test Application"
                font.pixelSize: 24
            }

            Text {
                text: "Page: " + window.currentPage
                font.pixelSize: 14
            }

            TextField {
                id: usernameField
                objectName: "usernameField"
                placeholderText: "Username"
                Layout.fillWidth: true
            }

            TextField {
                id: passwordField
                placeholderText: "Password"
                echoMode: TextInput.Password
                Layout.fillWidth: true
            }

            Button {
                id: loginButton
                objectName: "signInButton"
                text: "Sign In"
                Layout.fillWidth: true
                onClicked: window.signInClicks++
            }

            Button {
                id: otherButton
                text: "Other Action"
                Layout.fillWidth: true
                enabled: false
            }

            CheckBox {
                id: rememberMe
                text: "Remember me"
            }

            // Page switch that invalidates refs: both pages put their only
            // button at exactly the same place. Clicking "Keep Recording"
            // switches to the page whose button is "Discard Recording".
            StackLayout {
                Layout.fillWidth: true
                Layout.preferredHeight: 40
                Layout.maximumHeight: 40
                currentIndex: window.recordPage

                Item {
                    Button {
                        anchors.fill: parent
                        text: "Keep Recording"
                        onClicked: {
                            window.keepClicks++
                            window.recordPage = 1
                        }
                    }
                }
                Item {
                    Button {
                        anchors.fill: parent
                        text: "Discard Recording"
                        onClicked: window.discardClicks++
                    }
                }
            }

            // Same item, label flips after a click.
            Button {
                Layout.fillWidth: true
                text: window.recording ? "Stop Recording" : "Start Recording"
                onClicked: {
                    window.recording = !window.recording
                    window.recordToggles++
                }
            }

            // Destroyed when transientActive goes false.
            Loader {
                Layout.fillWidth: true
                Layout.preferredHeight: 40
                active: window.transientActive
                sourceComponent: Button {
                    text: "Transient Action"
                    onClicked: window.transientClicks++
                }
            }

            // Two buttons with the same text.
            RowLayout {
                Layout.fillWidth: true
                Button {
                    text: "Delete"
                    onClicked: window.lastDeleted = "first"
                }
                Button {
                    text: "Delete"
                    onClicked: window.lastDeleted = "second"
                }
            }

            // A card whose MouseArea label would be every text in it.
            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: 40
                color: "#f4f4f4"
                MouseArea {
                    anchors.fill: parent
                    onClicked: window.cardClicks++
                }
                Row {
                    spacing: 4
                    Repeater {
                        model: 10
                        Text { text: "c" + index }
                    }
                }
            }

            Item { Layout.fillHeight: true }
        }

        // ---- Right column: scrolling, delegates, clipping, waits, popup ----
        ColumnLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            spacing: 8

            // A button far below the fold: outside the ScrollView viewport
            // AND outside the window until the view is scrolled.
            ScrollView {
                id: formScroll
                objectName: "formScroll"
                Layout.fillWidth: true
                Layout.preferredHeight: 120

                Column {
                    width: formScroll.availableWidth
                    spacing: 8

                    Text { text: "Feedback form" }
                    Item { width: 1; height: 1200 }
                    Button {
                        objectName: "skipButton"
                        text: "Skip"
                        onClicked: window.skipClicks++
                    }
                }
            }

            // Delegates that are clickable only through a MouseArea; their
            // text lives in a sibling Text. Rows past the 4th are below the
            // fold (clipped by the list, overlapping the controls under it).
            ListView {
                id: patientList
                objectName: "patientList"
                Layout.fillWidth: true
                Layout.preferredHeight: 150
                clip: true
                cacheBuffer: 2000  // instantiate every row, deterministically
                model: ["Ada Lovelace", "Alan Turing", "Grace Hopper",
                        "Katherine Johnson", "Edsger Dijkstra", "Barbara Liskov",
                        "Donald Knuth", "Frances Allen", "John Backus",
                        "Radia Perlman"]
                delegate: Rectangle {
                    width: ListView.view.width
                    height: 40
                    color: index % 2 ? "#eeeeee" : "#ffffff"
                    MouseArea {
                        anchors.fill: parent
                        onClicked: window.lastPatient = modelData
                    }
                    Text {
                        anchors.verticalCenter: parent.verticalCenter
                        x: 8
                        text: modelData
                    }
                }
            }

            // Clipped by a parent that cannot scroll.
            Item {
                Layout.fillWidth: true
                Layout.preferredHeight: 40
                clip: true
                Button {
                    y: 60
                    text: "Clipped Away"
                    onClicked: window.clippedClicks++
                }
            }

            RowLayout {
                Button {
                    text: "Load Later"
                    onClicked: {
                        window.loadLaterClicks++
                        loadTimer.start()
                    }
                }
                Text {
                    id: loadedText
                    text: "Loaded!"
                    visible: false
                }
            }

            RowLayout {
                Button {
                    text: "Finish Saving"
                    onClicked: saveTimer.start()
                }
                Text {
                    id: savingText
                    text: "Saving..."
                }
            }

            Button {
                text: "Open Dialog"
                onClicked: modal.open()
            }

            // Repeater delegates clickable only through a TapHandler.
            Row {
                spacing: 8
                Repeater {
                    model: ["Tap One", "Tap Two"]
                    delegate: Rectangle {
                        width: 100
                        height: 40
                        color: "#ddeeff"
                        TapHandler { onTapped: window.lastTapped = modelData }
                        Text {
                            anchors.centerIn: parent
                            text: modelData
                        }
                    }
                }
            }

            // ItemDelegate rows: a control whose class name ends in none of
            // the known suffixes.
            Row {
                spacing: 8
                Repeater {
                    model: ["Pick Alpha", "Pick Beta"]
                    delegate: ItemDelegate {
                        width: 100
                        height: 40
                        text: modelData
                        onClicked: window.lastPicked = modelData
                    }
                }
            }

            Item { Layout.fillHeight: true }
        }
    }

    // ---- Review fixtures page (fixture === 1) ----
    Item {
        id: reviewPage
        anchors.fill: parent
        visible: window.fixture === 1

        Column {
            id: reviewLeft
            x: 20
            y: 20
            width: 360
            spacing: 8

            // A container whose title is drawn by a child label, with a
            // dangerous button at the container's centre: clicking the text
            // must hit the label, never the container's centre.
            Page {
                width: 300
                height: 140
                title: "Patients"
                header: Label { text: "Patients" }
                Button {
                    anchors.centerIn: parent
                    text: "Delete All"
                    onClicked: window.deleteAllClicks++
                }
            }

            // A title nothing draws: not visible text, so not a match.
            Page {
                width: 300
                height: 100
                title: "Archive"
                Button {
                    anchors.centerIn: parent
                    text: "Wipe Archive"
                    onClicked: window.wipeClicks++
                }
            }

            // The same text drawn by a button and held (undrawn) by a page.
            Row {
                spacing: 8
                Button {
                    text: "Reports"
                    onClicked: window.reportsClicks++
                }
                Page {
                    width: 100
                    height: 40
                    title: "Reports"
                }
            }

            // A button covered by a sibling overlay that takes clicks.
            Item {
                width: 300
                height: 40
                Button {
                    anchors.fill: parent
                    text: "Covered"
                    onClicked: window.coveredClicks++
                }
                Rectangle {
                    anchors.fill: parent
                    color: "#40000000"
                    MouseArea {
                        anchors.fill: parent
                        onClicked: window.overlayClicks++
                    }
                }
            }

            // A button that a non-modal popup (openTip()) covers exactly.
            Button {
                id: underTipButton
                width: 300
                text: "Under Tip"
                onClicked: window.underTipClicks++
            }

            // Scrolling this flickable hides its button, revealing another
            // button underneath at the same place.
            Flickable {
                id: hideOnScroll
                width: 300
                height: 60
                clip: true
                contentHeight: 600
                onContentYChanged: if (contentY > 10) hideOnScrollButton.visible = false
                Button {
                    y: 400
                    z: -1
                    width: 300
                    text: "Underneath"
                    onClicked: window.underneathClicks++
                }
                Button {
                    id: hideOnScrollButton
                    y: 400
                    width: 300
                    text: "Hide On Scroll"
                    onClicked: window.hideOnScrollClicks++
                }
            }

            // Text with nothing under it that handles clicks.
            Text { text: "Plain Caption" }
        }

        Column {
            id: reviewRight
            x: 420
            y: 20
            width: 360
            spacing: 8

            // A scrolling settings page holding an embedded list (its own
            // scroller) that starts below the fold, followed by more content.
            ScrollView {
                id: settingsScroll
                objectName: "settingsScroll"
                width: 340
                height: 200

                Column {
                    width: settingsScroll.availableWidth
                    spacing: 10
                    Text { text: "Settings" }
                    Item { width: 1; height: 400 }
                    ListView {
                        id: deviceList
                        objectName: "deviceList"
                        width: 300
                        height: 160
                        clip: true
                        cacheBuffer: 5000  // instantiate every row, deterministically
                        model: 40
                        delegate: Button {
                            width: 300
                            height: 40
                            text: "Device " + index
                            onClicked: window.lastDevice = index
                        }
                    }
                    Item { width: 1; height: 2000 }
                }
            }

            // Recycles delegates: every row's button is labelled "Open".
            ListView {
                id: reuseList
                objectName: "reuseList"
                width: 340
                height: 80
                clip: true
                reuseItems: true
                cacheBuffer: 0
                model: 50
                delegate: Row {
                    height: 40
                    spacing: 8
                    Text { text: "Row " + index; width: 80 }
                    Button {
                        text: "Open"
                        onClicked: window.lastOpened = index
                    }
                }
            }

            // Removing the first row shifts the others' index.
            Column {
                spacing: 4
                Repeater {
                    model: rowModel
                    delegate: Button {
                        text: "Remove " + name
                        onClicked: window.removed = name
                    }
                }
            }

            // Masked fields: the other echo modes that hide a field's
            // content, a field whose echo mode flips, and a clickable row
            // holding a password input (its composite label includes it).
            TextField {
                id: noEchoField
                objectName: "noEchoField"
                width: 300
                placeholderText: "PIN"
                echoMode: TextInput.NoEcho
            }
            TextField {
                id: editEchoField
                objectName: "editEchoField"
                width: 300
                placeholderText: "Passphrase"
                echoMode: TextInput.PasswordEchoOnEdit
                maximumLength: 8
            }
            TextField {
                id: keyField
                objectName: "keyField"
                width: 300
                placeholderText: "Network key"
                echoMode: window.showKey ? TextInput.Normal : TextInput.Password
            }
            Rectangle {
                width: 300
                height: 30
                color: "#f4f4f4"
                Row {
                    spacing: 8
                    Text { text: "Saved key" }
                    TextInput {
                        id: savedKeyInput
                        width: 120
                        height: 20
                        echoMode: TextInput.Password
                    }
                }
                MouseArea {   // on top: the whole row is one click target
                    anchors.fill: parent
                    onClicked: window.savedKeyClicks++
                }
            }
        }
    }

    // ---- Masked content shown elsewhere (fixture === 2) ----
    // Items whose text is a masked field's content: through an alias (the
    // LabeledTextField shape, a TapHandler wrapper, a disabled wrapper, a
    // wrapper inside a clickable card) or a binding (a hidden page's
    // password field, a closed popup's field inside a longer text).
    Column {
        id: wrapPage
        x: 20
        y: 20
        width: 500
        spacing: 8
        visible: window.fixture === 2

        LabeledTextField {
            id: loginWrap
            objectName: "loginWrap"
            width: 360
            label: "Login password"
            placeholder: "Enter your password"
            isPassword: true
        }

        Item {
            objectName: "tapWrap"
            property alias text: tapField.text
            width: 360
            height: 44
            TapHandler { onTapped: window.tapWrapTaps++ }
            TextField {
                id: tapField
                objectName: "tapField"
                width: 300
                placeholderText: "Tap password"
                echoMode: TextInput.Password
            }
        }

        ColumnLayout {
            objectName: "disabledWrap"
            property alias text: disabledField.text
            enabled: false
            width: 360
            TextField {
                id: disabledField
                objectName: "lockedField"
                Layout.fillWidth: true
                placeholderText: "Locked password"
                echoMode: TextInput.Password
            }
        }

        Rectangle {
            width: 360
            height: 80
            color: "#eeeeee"
            ColumnLayout {
                objectName: "cardWrap"
                property alias text: cardField.text
                anchors.fill: parent
                Label { text: "Card key" }
                TextField {
                    id: cardField
                    objectName: "cardField"
                    Layout.fillWidth: true
                    placeholderText: "Key"
                    echoMode: TextInput.Password
                }
            }
            MouseArea {   // under the wrapper: the card's click target
                anchors.fill: parent
                z: -1
                onClicked: window.cardWrapClicks++
            }
        }

        Text { objectName: "mirrorText"; text: passwordField.text }
        Text { objectName: "vaultText"; text: "Vault key: " + vaultField.text }
    }

    Popup {
        id: vaultPopup
        objectName: "vaultPopup"
        contentItem: TextField {
            id: vaultField
            objectName: "vaultField"
            echoMode: TextInput.Password
        }
    }

    // Entirely outside the window, with nothing that could scroll it in.
    Button {
        x: 100
        y: window.height + 200
        text: "Beyond Window"
        onClicked: window.beyondClicks++
    }

    Popup {
        id: modal
        objectName: "confirmDialog"
        modal: true
        x: 250
        y: 250
        width: 300
        height: 120
        closePolicy: Popup.NoAutoClose
        contentItem: Column {
            spacing: 8
            Text { text: "Really?" }
            Button {
                text: "Close Dialog"
                onClicked: {
                    window.dialogClicks++
                    modal.close()
                }
            }
        }
    }

    Popup {
        id: tipPopup
        objectName: "tipPopup"
        modal: false
        closePolicy: Popup.NoAutoClose
        contentItem: Item {}
    }

    function openTip() {
        var p = underTipButton.mapToItem(null, 0, 0)
        tipPopup.x = p.x
        tipPopup.y = p.y
        tipPopup.width = underTipButton.width
        tipPopup.height = underTipButton.height
        tipPopup.open()
        return true
    }

    function closeTip() {
        tipPopup.close()
        return true
    }

    Timer {
        id: loadTimer
        interval: 300
        onTriggered: loadedText.visible = true
    }

    Timer {
        id: saveTimer
        interval: 300
        onTriggered: savingText.visible = false
    }
}
