-- Ikemen GO mod for /fight: prints the fight's state as a FIGHTLOG json line whenever it changes.
-- The bot copies this into external/mods and narrates from the lines (utils/games/fight.py).
-- NOTE: mods only load with -loadmotif, quick vs without it starts before external/mods is read

local last = ""

local function snapshot(p)
	if not player(p) then return nil end
	return string.format(
		'{"name":%q,"life":%d,"lifemax":%d,"combo":%d,"move":%q,"win":%s,"ko":%s,"perfect":%s,"rounds":%d}',
		name(), life(), lifeMax(), comboCount(), moveType(), tostring(win()), tostring(winKO()),
		tostring(winPerfect()), roundsWon())
end

hook.add("loop", "fightlog", function()
	if gameMode() ~= "quickvs" then return end
	local p1, p2 = snapshot(1), snapshot(2)
	if p1 == nil or p2 == nil then return end
	local line = string.format('{"round":%d,"state":%d,"over":%s,"p1":%s,"p2":%s',
		roundNo(), roundState(), tostring(matchOver()), p1, p2)
	-- 2v2: p3 fights beside p1, p4 beside p2
	for p = 3, 4 do
		local mate = snapshot(p)
		if mate ~= nil then line = line .. string.format(',"p%d":%s', p, mate) end
	end
	line = line .. "}"
	if line ~= last then
		last = line
		print("FIGHTLOG " .. line)
		io.stdout:flush()
	end
end)
