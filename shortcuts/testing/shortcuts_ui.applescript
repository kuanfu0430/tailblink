-- 操作測試捷徑的視窗：依序回答清單，並只允許測試捷徑自己的權限詢問。
-- 用法：osascript shortcuts_ui.applescript <捷徑名稱> [<清單標題> <第幾列，0 為取消>]...
-- 需要「輔助使用」權限；由 native_test.py 啟動，捷徑結束後中止。
on run arguments
	set shortcutName to item 1 of arguments
	set nextItem to 2
	set lastError to ""
	repeat
		try
			tell application "System Events" to tell process "ShortcutsViewService"
				repeat with w in windows
					set box to group 1 of w
					set message to value of static text 1 of box
					if message contains shortcutName and message contains "允許" then
						my press(box, true)
						log "ALLOW " & message
					else if nextItem < (count of arguments) and message is item nextItem of arguments then
						set choice to (item (nextItem + 1) of arguments) as integer
						set entries to rows of outline 1 of scroll area 1 of box
						set labels to ""
						repeat with entry in entries
							set labels to labels & (value of static text 1 of UI element 1 of entry) & linefeed
						end repeat
						if choice > 0 then set selected of item choice of entries to true
						my press(box, choice > 0)
						log "MENU " & message & linefeed & labels
						set nextItem to nextItem + 2
						delay 0.5
					end if
				end repeat
			end tell
		on error message number code
			-- 沒有視窗或視窗在讀取途中關閉（-1719、-1728）屬正常情況，其他錯誤要留下紀錄。
			if code is -128 then error number -128
			if code is not -1719 and code is not -1728 and message is not lastError then
				set lastError to message
				log "ERROR " & code & " " & message
			end if
		end try
		delay 0.15
	end repeat
end run

-- 確認鈕在最右側，取消鈕在最左側；較窄的按鈕是說明與分享圖示。
on press(box, useRightmost)
	tell application "System Events"
		set target to missing value
		set edge to 0
		repeat with b in (get buttons of box)
			set {x, y} to position of b
			set {wide, high} to size of b
			if wide > 40 and (target is missing value or (useRightmost and x > edge) or (not useRightmost and x < edge)) then
				set target to contents of b
				set edge to x
			end if
		end repeat
		perform action "AXPress" of target
	end tell
end press
