-- JSON-lines command loop inside headless PoB2. Run by host.py with the
-- runtime copy as the working directory. Requests come from stdin; replies go
-- through host_write() (from host.py), the only writer of the protocol channel.
-- PoB2's own console prints go to stderr.
--
-- Request:  {"id": int, "cmd": str, "args": {}}
-- Response: {"id": int, "ok": bool, "result": any, "error": str|null}

package.path = "./?.lua;./lua/?.lua;./lua/?/init.lua;" .. package.path
package.cpath = "./?.dll;" .. package.cpath
arg = {}
io.read = function() return "" end -- the wrapper waits on io.read after a startup error
local stdin = io.stdin

dofile("HeadlessWrapper.lua")
if __mainObject__.promptMsg then
	error("PoB2 startup failed: " .. tostring(__mainObject__.promptMsg))
end

local json = require("dkjson")
local EMPTY_OBJECT = { __jsontype = "object" }

local function object(t)
	return setmetatable(t or {}, EMPTY_OBJECT)
end

local function num(x)
	x = tonumber(x) or 0
	if x ~= x or x == math.huge or x == -math.huge then return 0 end
	return x
end

local function orNull(x)
	if x == nil then return json.null end
	return x
end

local function currentBuild()
	build = __mainObject__.main.modes["BUILD"]
	return build
end

local function readFile(path)
	local f = assert(io.open(path, "rb"))
	local body = f:read("*a")
	f:close()
	return body
end

-- Every recalculation goes through here.
local function recalc()
	build.buildFlag = true
	build.calcsTab:BuildOutput()
	runCallback("OnFrame")
end

local function summary()
	local spec = build.spec
	local asc = spec.curAscendClassName
	if asc == nil or asc == "" or asc == "None" then asc = json.null end
	return { class_name = spec.curClassName, ascendancy = asc, level = build.characterLevel }
end

local function gemInfo(gem)
	local data = gem.gemData
	local effect = data and data.grantedEffect
	return {
		name = (data and data.name) or gem.nameSpec or "?",
		gem_id = gem.gemId or "",
		is_support = (effect and effect.support) and true or false,
		enabled = gem.enabled ~= false,
		tier = orNull(data and data.Tier),
		family = orNull(data and data.gemFamily),
	}
end

-- Support socket count per active skill gem name, from the last character
-- import (PoE API character.skills[].sockets). Empty for build XML sources:
-- PoB2 itself has no per-group socket count.
local socketCounts = {}

local function readSocketCounts(char)
	local counts = {}
	for _, skill in ipairs(char.skills or {}) do
		local name = skill.typeLine or skill.baseType
		if name and type(skill.sockets) == "table" then
			counts[name] = math.max(counts[name] or 0, #skill.sockets)
		end
	end
	return counts
end

local function groupInfo(index, group)
	local gems, active = {}, {}
	for _, gem in ipairs(group.gemList or {}) do
		local info = gemInfo(gem)
		gems[#gems + 1] = info
		if not info.is_support then active[#active + 1] = info.name end
	end
	return {
		index = index,
		label = table.concat(active, " + "),
		gems = gems,
		dps = 0,
		support_slots = orNull(active[1] and socketCounts[active[1]]),
	}
end

-- Stats from a calc output table (default: the build's current main output).
local function stats(output)
	local o = output or build.calcsTab.mainOutput or {}
	local warnings = {}
	local lines = build.controls.warnings and build.controls.warnings.lines
	for _, line in ipairs(lines or {}) do warnings[#warnings + 1] = tostring(line) end
	return {
		total_dps = num(o.TotalDPS),
		combined_dps = num(o.CombinedDPS),
		total_ehp = num(o.TotalEHP),
		life = num(o.Life),
		energy_shield = num(o.EnergyShield),
		evasion = num(o.Evasion),
		warnings = warnings,
	}
end

local commands = {}

function commands.ping()
	return "pong"
end

function commands.load_character(args)
	local decoded = assert(json.decode(readFile(args.path)), "invalid character JSON")
	local char = decoded.character or decoded
	newBuild()
	currentBuild()
	socketCounts = readSocketCounts(char)
	build.importTab:ImportPassiveTreeAndJewels(char)
	build.calcsTab:BuildOutput()
	build.importTab:ImportItemsAndSkills(char)
	runCallback("OnFrame")
	recalc()
	return summary()
end

function commands.load_build_xml(args)
	loadBuildFromXML(readFile(args.path), args.path)
	currentBuild()
	socketCounts = {}
	recalc()
	return summary()
end

function commands.list_skills()
	local list = build.skillsTab.socketGroupList
	local main = build.mainSocketGroup
	local groups = {}
	local ok, err = pcall(function()
		for i, group in ipairs(list) do
			local info = groupInfo(i, group)
			build.mainSocketGroup = i
			recalc()
			info.dps = num(build.calcsTab.mainOutput.CombinedDPS)
			groups[#groups + 1] = info
		end
	end)
	build.mainSocketGroup = main
	recalc()
	if not ok then error(err, 0) end
	return groups
end

function commands.set_main_skill(args)
	local index = tonumber(args.index)
	local count = #build.skillsTab.socketGroupList
	if not index or index < 1 or index > count or index % 1 ~= 0 then
		error(string.format("skill group index out of range: %s (have %d)", tostring(args.index), count), 0)
	end
	build.mainSocketGroup = index
	recalc()
	return object()
end

local PRESET_BOSS = { boss = "Boss", mapping = "None" }

local function setConfig(var, value)
	local tab = build.configTab
	tab.configSets[tab.activeConfigSetId].input[var] = value
	local control = tab.varControls and tab.varControls[var]
	if control then -- keep the widget in step: some option appliers read it
		if control.SelByValue then control:SelByValue(value, "val") else control.state = value end
	end
	tab:BuildModList()
end

function commands.set_preset(args)
	local value = PRESET_BOSS[args.preset]
	if not value then error("unknown preset: " .. tostring(args.preset), 0) end
	setConfig("enemyIsBoss", value)
	recalc()
	return object()
end

function commands.set_condition(args)
	if type(args.var) ~= "string" or type(args.value) ~= "boolean" then
		error("set_condition needs var:string and value:boolean", 0)
	end
	if not (build.configTab.varControls and build.configTab.varControls[args.var]) then
		error("unknown config option: " .. args.var, 0)
	end
	setConfig(args.var, args.value)
	recalc()
	return stats()
end

function commands.stats()
	return stats()
end

-- What-if helpers. Every what-if runs with the group as the main skill and
-- restores the build exactly (gem lists, main group, outputs), even on error.

local function socketGroup(args)
	local list = build.skillsTab.socketGroupList
	local index = tonumber(args.group)
	if not index or index % 1 ~= 0 or not list[index] then
		error(string.format("skill group index out of range: %s (have %d)", tostring(args.group), #list), 0)
	end
	return index, list[index]
end

local function gemIndex(group, value, what)
	local index = tonumber(value)
	if not index or index % 1 ~= 0 or not group.gemList[index] then
		error(string.format("%s out of range: %s (have %d)", what, tostring(value), #group.gemList), 0)
	end
	return index
end

-- Runs edit(group) then fn() with the group as main skill; restores everything after.
local function whatIf(index, group, edit, fn)
	local main = build.mainSocketGroup
	local gems, enabled = {}, {}
	for i, gem in ipairs(group.gemList) do gems[i], enabled[i] = gem, gem.enabled end
	local mainActive, mainActiveCalcs = group.mainActiveSkill, group.mainActiveSkillCalcs
	local ok, result = pcall(function()
		build.mainSocketGroup = index
		if edit then
			edit(group)
			build.skillsTab:ProcessSocketGroup(group)
		end
		recalc()
		return fn()
	end)
	for i = #group.gemList, 1, -1 do group.gemList[i] = nil end
	for i, gem in ipairs(gems) do gem.enabled = enabled[i]; group.gemList[i] = gem end
	group.mainActiveSkill, group.mainActiveSkillCalcs = mainActive, mainActiveCalcs
	build.skillsTab:ProcessSocketGroup(group)
	build.mainSocketGroup = main
	recalc()
	if not ok then error(result, 0) end
	return result
end

-- Stats with edit(group) applied, computed by PoB's misc calculator the way the
-- gem dropdown previews a gem (GemSelectControl:CalcOutputWithThisGem): no
-- BuildOutput, so the build's outputs never change. A group that is not the
-- main one is calculated as main through the calculator's mainSocketGroup
-- override. The gem list, main group and active skill choice are restored even
-- on error.
local function miscWhatIf(index, group, edit)
	local main = build.mainSocketGroup
	local gems, enabled = {}, {}
	for i, gem in ipairs(group.gemList) do gems[i], enabled[i] = gem, gem.enabled end
	local mainActive, mainActiveCalcs = group.mainActiveSkill, group.mainActiveSkillCalcs
	local ok, result = pcall(function()
		if edit then edit(group) end
		local calcFunc = build.calcsTab:GetMiscCalculator()
		local override = index ~= main and { mainSocketGroup = index } or nil
		return stats(calcFunc(override, false))
	end)
	for i = #group.gemList, 1, -1 do group.gemList[i] = nil end
	for i, gem in ipairs(gems) do gem.enabled = enabled[i]; group.gemList[i] = gem end
	group.mainActiveSkill, group.mainActiveSkillCalcs = mainActive, mainActiveCalcs
	build.mainSocketGroup = main
	if not ok then error(result, 0) end
	return result
end

local function groupActiveSkills(group)
	local found = {}
	local env = build.calcsTab.mainEnv
	for _, skill in ipairs((env and env.player.activeSkillList) or {}) do
		if skill.socketGroup == group then found[#found + 1] = skill end
	end
	return found
end

function commands.support_candidates(args)
	local index, group = socketGroup(args)
	local maxTier = tonumber(args.max_tier)
	if not maxTier then error("support_candidates needs max_tier:number", 0) end
	local function collect()
		local skills = groupActiveSkills(group)
		if not skills[1] then error("no active skill in group " .. index, 0) end
		local have = {}
		for _, gem in ipairs(group.gemList) do have[gem.gemId or ""] = true end
		local out = {}
		for gemId, data in pairs(build.data.gems) do
			local effect = data.grantedEffect
			local lineage = data.tags and data.tags.lineage and true or false
			local tier = tonumber(data.Tier)
			if data.tags and data.tags.support and effect and effect.support and not have[gemId]
				and (lineage or (tier and tier >= 1 and tier <= maxTier)) then
				for _, skill in ipairs(skills) do
					if calcLib.canGrantedEffectSupportActiveSkill(effect, skill) then
						out[#out + 1] = { gem_id = gemId, name = data.name, tier = orNull(tier),
							family = orNull(data.gemFamily), lineage = lineage }
						break
					end
				end
			end
		end
		table.sort(out, function(a, b) return a.gem_id < b.gem_id end)
		return out
	end
	if groupActiveSkills(group)[1] then return collect() end
	return whatIf(index, group, nil, collect) -- group not in mainEnv: make it main for a moment
end

function commands.support_remove(args)
	local index, group = socketGroup(args)
	local gi = gemIndex(group, args.gem_index, "gem_index")
	return miscWhatIf(index, group, function(g) g.gemList[gi].enabled = false end)
end

function commands.support_add(args)
	local index, group = socketGroup(args)
	local data = build.data.gems[args.gem_id or ""]
	if not (data and data.grantedEffect and data.grantedEffect.support) then
		error("unknown support gem: " .. tostring(args.gem_id), 0)
	end
	local replace = args.replace_index ~= nil and gemIndex(group, args.replace_index, "replace_index") or nil
	-- gemData/skillId set directly, as ProcessSocketGroup would, so the calculator sees the gem.
	local gem = { nameSpec = data.name, gemId = args.gem_id, skillId = data.grantedEffectId, gemData = data,
		level = 1, quality = 0, enabled = true, enableGlobal1 = true, enableGlobal2 = true, count = 1,
		corruptLevel = 0, support = true }
	return miscWhatIf(index, group, function(g)
		if replace then g.gemList[replace] = gem else g.gemList[#g.gemList + 1] = gem end
	end)
end

function commands.group_dps(args)
	local index, group = socketGroup(args)
	return miscWhatIf(index, group, nil).combined_dps
end

-- Passive what-ifs. Targets are unallocated, non-ascendancy nodes reachable
-- within max_points: notables, keystones, and small nodes with at least one
-- stat that is not a plain attribute (+Str/+Dex/+Int). Attribute travel nodes,
-- sockets, masteries and start nodes are never targets.

local ATTRIBUTE_ONLY = { "^%+%d+ to Strength$", "^%+%d+ to Dexterity$", "^%+%d+ to Intelligence$",
	"^%+%d+ to all Attributes$", "^%+%d+ to Strength and Dexterity$",
	"^%+%d+ to Strength and Intelligence$", "^%+%d+ to Dexterity and Intelligence$" }

local function isAttributeLine(line)
	for _, pattern in ipairs(ATTRIBUTE_ONLY) do
		if tostring(line):match(pattern) then return true end
	end
	return false
end

local function isStatNode(node)
	if node.isAttribute then return false end
	for _, line in ipairs(node.sd or {}) do
		if not isAttributeLine(line) then return true end
	end
	return false
end

local function isTarget(node)
	if node.alloc or node.ascendancyName then return false end
	if node.type == "Notable" or node.type == "Keystone" then return true end
	return node.type == "Normal" and isStatNode(node)
end

function commands.passive_candidates(args)
	local maxPoints = tonumber(args.max_points)
	if not maxPoints then error("passive_candidates needs max_points:number", 0) end
	local out = {}
	for id, node in pairs(build.spec.nodes) do
		local dist = node.pathDist
		if isTarget(node) and dist and dist >= 1 and dist <= maxPoints
			and node.path and #node.path == dist then
			local ids, names = {}, {}
			for i, step in ipairs(node.path) do ids[i], names[i] = step.id, step.dn or tostring(step.id) end
			out[#out + 1] = { target_id = id, target_name = node.dn or tostring(id),
				nodes = ids, node_names = names, points = dist }
		end
	end
	table.sort(out, function(a, b) return a.target_id < b.target_id end)
	return out
end

-- Stats with the nodes added through PoB's misc calculator (as the tree
-- tooltip does); the build itself is not changed.
function commands.passive_eval(args)
	if type(args.nodes) ~= "table" or not args.nodes[1] then
		error("passive_eval needs nodes:[id...]", 0)
	end
	local add = {}
	for _, id in ipairs(args.nodes) do
		local node = build.spec.nodes[tonumber(id)]
		if not node then error("unknown passive node: " .. tostring(id), 0) end
		if node.alloc then error("passive node already allocated: " .. tostring(id), 0) end
		add[node] = true
	end
	local calcFunc = build.calcsTab:GetMiscCalculator()
	return stats(calcFunc({ addNodes = add }))
end

-- Obtainable active skill gems with their tags. Tier 0 / missing Tier gems
-- cannot come from uncut gems and are left out; supports are never listed.
function commands.skill_gems(args)
	local maxTier = tonumber(args.max_tier)
	if not maxTier then error("skill_gems needs max_tier:number", 0) end
	local out = {}
	for gemId, data in pairs(build.data.gems) do
		local effect = data.grantedEffect
		local tier = tonumber(data.Tier)
		if effect and not effect.support and not (data.tags and data.tags.support)
			and tier and tier >= 1 and tier <= maxTier then
			local tags = {}
			for tag, on in pairs(data.tags or {}) do
				if on then tags[#tags + 1] = tag end
			end
			table.sort(tags)
			out[#out + 1] = { gem_id = gemId, name = data.name, tier = tier, tags = tags }
		end
	end
	table.sort(out, function(a, b) return a.gem_id < b.gem_id end)
	return out
end

local function reply(id, ok, result, err)
	host_write(json.encode({ id = id, ok = ok, result = orNull(result), error = orNull(err) }))
end

host_write(json.encode({ ready = true, version = __mainObject__.versionNumber }))

while true do
	local line = stdin:read("*l")
	if line == nil then break end
	local req = json.decode(line)
	if type(req) ~= "table" then
		reply(json.null, false, nil, "invalid request")
	else
		local handler = commands[req.cmd]
		if not handler then
			reply(req.id, false, nil, "unknown command: " .. tostring(req.cmd))
		else
			local ok, result = xpcall(function() return handler(req.args or {}) end, function(e)
				io.stderr:write(debug.traceback(tostring(e), 2), "\n")
				return tostring(e)
			end)
			if ok then reply(req.id, true, result, nil) else reply(req.id, false, nil, result) end
		end
	end
end
