"""Localized, guarded Mail menu fallback. Inputs are quoted AppleScript literals."""
from __future__ import annotations


def delete_dialog_script(spec: str, account: str | None, name: str) -> str:
    """Fail closed on a different selection, hierarchy, sheet or language."""
    account_guard = (
        f'if (id of account of pickedBox as text) is not {account} then return false'
        if account else 'if (account of pickedBox) is not missing value then return false'
    )
    return f'''on safeSelection()
    tell application "Mail"
        set picked to selected mailboxes of message viewer 1
        if (count of picked) is not 1 then return false
        set pickedBox to item 1 of picked
        if (name of pickedBox as text) is not {name} then return false
        {account_guard}
        if pickedBox is not ({spec}) then return false
        if (count of messages of pickedBox) is not 0 then return false
        if (count of mailboxes of pickedBox) is not 0 then return false
        return true
    end tell
end safeSelection
tell application "Mail"
    reopen
    activate
    if (count of message viewers) is 0 then make new message viewer
    set selected mailboxes of message viewer 1 to {{{spec}}}
end tell
repeat 30 times
    if my safeSelection() then exit repeat
    delay 0.15
end repeat
if not my safeSelection() then return "SELECTION_CHANGED"
tell application "System Events" to tell process "Mail"
    set frontmost to true
    if exists sheet 1 of window 1 then return "UNEXPECTED_SHEET"
    set menuOptions to {{{{"Mailbox", "Delete Mailbox…", "Delete"}}, {{"邮箱", "删除邮箱…", "删除"}}, {{"信箱", "刪除信箱…", "刪除"}}, {{"郵箱", "刪除郵箱…", "刪除"}}}}
    set confirmTitle to ""
    repeat with optionRow in menuOptions
        set menuTitle to item 1 of optionRow as text
        set commandTitle to item 2 of optionRow as text
        if exists menu item commandTitle of menu menuTitle of menu bar 1 then
            if not (enabled of menu item commandTitle of menu menuTitle of menu bar 1) then return "DISABLED"
            if not my safeSelection() then return "SELECTION_CHANGED"
            set confirmTitle to item 3 of optionRow as text
            click menu item commandTitle of menu menuTitle of menu bar 1
            exit repeat
        end if
    end repeat
    if confirmTitle is "" then return "UNSUPPORTED_MENU"
    repeat 40 times
        if exists sheet 1 of window 1 then exit repeat
        delay 0.15
    end repeat
    if not (exists sheet 1 of window 1) then return "NO_SHEET"
    set targetName to {name}
    set headings to value of static texts of sheet 1 of window 1
    set matchesTitle to false
    repeat with heading in headings
        set caption to heading as text
        considering case
            if caption contains ("“" & targetName & "”") or caption contains ("「" & targetName & "」") or caption contains (quote & targetName & quote) then set matchesTitle to true
        end considering
    end repeat
    if not matchesTitle then return "WRONG_DIALOG"
    if not my safeSelection() then return "SELECTION_CHANGED"
    if (value of static texts of sheet 1 of window 1) is not headings then return "DIALOG_CHANGED"
    click button confirmTitle of sheet 1 of window 1
    return "DELETED"
end tell
'''
