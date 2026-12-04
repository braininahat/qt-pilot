import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// The shape of ultraspeech's LabeledTextField (its login page's password
// input): a label over a TextField, the wrapper's `text` an alias of the
// field's, and the field a password field when `isPassword`. The class name
// ends in "TextField", so qt-pilot lists the wrapper itself as a control.
ColumnLayout {
    id: root

    property string label: ""
    property string placeholder: ""
    property alias text: field.text
    property bool isPassword: false
    readonly property alias field: field

    Label { text: root.label }

    TextField {
        id: field
        Layout.fillWidth: true
        placeholderText: root.placeholder
        echoMode: root.isPassword ? TextInput.Password : TextInput.Normal
    }
}
