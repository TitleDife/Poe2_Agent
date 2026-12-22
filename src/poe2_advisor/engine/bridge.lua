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
			local lineage = data.tags and data.tags.lineage
			local tier = tonumber(data.Tier)
			if data.tags and data.tags.support and effect and effect.support and not have[gemId]
				and not lineage and tier and tier >= 1 and tier <= maxTier then
				for _, skill in ipairs(skills) do
					if calcLib.canGrantedEffectSupportActiveSkill(effect, skill) then
						out[#out + 1] = { gem_id = gemId, name = data.name, tier = orNull(tier),
							family = orNull(data.gemFamily) }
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

-- Passive tree view. Coordinates are PoB's tree space (scaleImage is 1 for
-- PoE2): x right, y down, the same as a canvas. Node art mirrors
-- PassiveTreeView:Draw, and every sprite is a tree-asset manifest key
-- "<base>|<ddsCoords name>" (base = dds file name up to the first "_<digit>",
-- the rule tree_assets.py uses), or null when PoB has no art for it.

-- ddsCoords name -> { base = true } for every texture file that holds it.
local function assetBases(tree)
	if tree.advisorAssetBases then return tree.advisorAssetBases end
	local index = {}
	for file, coords in pairs(tree.ddsCoords or {}) do
		local base = file:match("^(.-)_%d") or file
		if base ~= "legion" then -- not converted: the tree never draws it
			for name in pairs(coords) do
				index[name] = index[name] or {}
				index[name][base] = true
			end
		end
	end
	tree.advisorAssetBases = index
	return index
end

-- Manifest key for an asset name: the preferred base if it holds the name,
-- else the first other base that is not a "-disabled" copy.
local function spriteKey(tree, name, prefer)
	local bases = name and assetBases(tree)[name]
	if not bases then return json.null end
	if prefer and bases[prefer] then return prefer .. "|" .. name end
	local list = {}
	for base in pairs(bases) do
		if not base:match("%-disabled$") then list[#list + 1] = base end
	end
	table.sort(list)
	return list[1] and (list[1] .. "|" .. name) or json.null
end

local function shownAscendancies(spec)
	local shown = {}
	if spec.curAscendClassBaseName then shown[spec.curAscendClassBaseName] = true end
	local second = spec.curSecondaryAscendClass
	if second and second.id then shown[second.id] = true end
	return shown
end

-- Nodes the tree view shows: grouped, positioned, not decoration-only, and
-- not part of an ascendancy the character does not have.
local function isShown(node, shown)
	if not node.group or not node.x or node.type == "OnlyImage" then return false end
	return not node.ascendancyName or shown[node.ascendancyName] == true
end

local function treeType(node)
	if node.type == "ClassStart" then return "class_start" end
	if node.type == "AscendClassStart" then return "ascendancy_start" end
	if node.ascendancyName then return "ascendancy" end
	if node.type == "Socket" or node.containJewelSocket then return "jewel" end
	if node.type == "Keystone" then return "keystone" end
	if node.type == "Notable" then return "notable" end
	if node.isAttribute then return "attribute" end
	return "normal"
end

-- Art per node as PassiveTreeView:Draw picks it. icon = PoB's base image
-- (inactive: the skills-disabled copy the game shows for unallocated nodes);
-- frame_* = PoB's overlay per state. size = half-extents in tree units (PoB
-- draws each image centred on the node, 2 * size wide).
local function nodeArt(tree, node)
	local target = node.targetSize or {}
	local overlaySize = target.overlay and target.overlay.width or target.width or 0
	local art = { icon_active = json.null, icon_inactive = json.null, frame_unalloc = json.null,
		frame_alloc = json.null, frame_path = json.null }
	local size = { icon = target.width or 0, frame = overlaySize }
	if node.type == "ClassStart" then
		size = { icon = 0, frame = 0 } -- PoB draws no node art; the class background shows it
	elseif node.type == "AscendClassStart" then
		local middle = "AscendancyMiddle"
		if node.ascendancyName and tree.secondaryAscendNameMap and tree.secondaryAscendNameMap[node.ascendancyName] then
			middle = "Azmeri" .. middle
		end
		local key = spriteKey(tree, middle)
		art.frame_unalloc, art.frame_alloc, art.frame_path = key, key, key
		size = { icon = 0, frame = overlaySize }
	elseif node.type == "Socket" or node.containJewelSocket then
		-- The socket frame is PoB's base image (node size); a socketed jewel is the overlay.
		local overlay = node.overlay or {}
		art.frame_unalloc = spriteKey(tree, overlay.unalloc)
		art.frame_alloc = spriteKey(tree, overlay.alloc)
		art.frame_path = spriteKey(tree, overlay.path)
		local _, jewel = build.itemsTab:GetSocketAndJewelForNodeID(node.id)
		if node.alloc and jewel then
			local name = jewel.baseName
			if jewel.rarity == "UNIQUE" and assetBases(tree)[jewel.title] then name = jewel.title end
			art.icon_active = spriteKey(tree, name)
		end
		size = { icon = overlaySize, frame = target.width or 0 }
	else
		local active = spriteKey(tree, node.icon, "skills")
		local base = active ~= json.null and active:match("^(.-)|")
		local disabled = base and assetBases(tree)[node.icon][base .. "-disabled"]
		art.icon_active = active
		-- No disabled copy: the active icon is used (PoB tints unallocated icons half grey).
		art.icon_inactive = disabled and (base .. "-disabled|" .. node.icon) or active
		local overlay = node.overlay or {}
		art.frame_unalloc = spriteKey(tree, overlay.unalloc)
		art.frame_alloc = spriteKey(tree, overlay.alloc)
		art.frame_path = spriteKey(tree, overlay.path)
	end
	return art, size
end

-- Layout numbers are rounded to keep the multi-megabyte reply smaller.
local function roundTo(x, digits)
	local m = 10 ^ digits
	return math.floor(x * m + 0.5) / m
end

-- Connector between two shown nodes, mirroring PassiveTree:BuildConnector:
-- arc = null for a straight line, else a circle arc for canvas
-- ctx.arc(cx, cy, r, start, end) with anticlockwise = false (angles in
-- radians, measured from +x towards +y, i.e. clockwise on screen since y
-- points down; end > start and end - start <= pi).
local function connectorArc(tree, a, b, connection)
	local cx, cy, r
	local orbit = connection.orbit or 0
	if orbit ~= 0 and tree.orbitRadii[math.abs(orbit) + 1] then
		r = tree.orbitRadii[math.abs(orbit) + 1] * tree.scaleImage
		local dx, dy = b.x - a.x, b.y - a.y
		local dist = math.sqrt(dx * dx + dy * dy)
		if dist == 0 or dist >= r * 2 then return json.null end
		local perp = math.sqrt(r * r - (dist * dist) / 4) * (orbit > 0 and 1 or -1)
		cx = a.x + dx / 2 + perp * (dy / dist)
		cy = a.y + dy / 2 - perp * (dx / dist)
	elseif a.g == b.g and a.o == b.o and orbit == 0 then
		r = (tree.orbitRadii[a.o + 1] or 0) * tree.scaleImage
		if r <= 0 then return json.null end
		cx, cy = a.group.x * tree.scaleImage, a.group.y * tree.scaleImage
	else
		return json.null
	end
	local start = math.atan2(a.y - cy, a.x - cx)
	local stop = math.atan2(b.y - cy, b.x - cx)
	local sweep = (stop - start) % (2 * math.pi)
	if sweep > math.pi then
		start, sweep = stop, 2 * math.pi - sweep
	end
	return { cx = roundTo(cx, 2), cy = roundTo(cy, 2), r = r, start = roundTo(start, 6),
		["end"] = roundTo(start + sweep, 6) }
end

local function pathIds(path)
	local ids, names = {}, {}
	for i = #path, 1, -1 do -- PoB's node.path is target first; reply tree -> target
		ids[#ids + 1] = path[i].id
		names[#names + 1] = path[i].dn or tostring(path[i].id)
	end
	return ids, names
end

-- Manifest key for a background image: a ddsCoords sprite, else a plain tree
-- PNG (manifest "images", keyed by file stem).
local function artKey(tree, name)
	local key = spriteKey(tree, name)
	if key ~= json.null then return key end
	local asset = tree.assets and tree.assets[name]
	local file = asset and asset[1]
	return file and file:match("([^/]+)%.png$") or json.null
end

-- Class and ascendancy background art as PassiveTreeView:Draw places it: each
-- image centred on (x, y), w x h in tree units (PoB's DrawAsset draws twice
-- the stored width/height). Order = draw order. PoB also draws BGTreeActive
-- rotated towards the class start; that rotated quad is left out.
local function classArt(spec)
	local tree = spec.tree
	local out = {}
	local function add(name, x, y, w, h)
		local key = artKey(tree, name)
		if key ~= json.null and w and h and w > 0 and h > 0 then
			out[#out + 1] = { key = key, x = roundTo(x * tree.scaleImage, 2), y = roundTo(y * tree.scaleImage, 2),
				w = 2 * w, h = 2 * h }
		end
	end
	local class = tree.classes[spec.curClassId]
	local bg = class and class.background
	if bg then
		local image = bg.image
		local asc = spec.curAscendClassId ~= 0 and class.classes[spec.curAscendClassId]
		if asc and asc.background then image = asc.background.image end
		add(image, bg.x, bg.y, bg.width, bg.height)
		if bg.bg then add("BGTree", bg.x, bg.y, bg.bg.width, bg.bg.height) end
	end
	local shown = shownAscendancies(spec)
	local names = {}
	for name in pairs(shown) do names[#names + 1] = name end
	table.sort(names)
	for _, name in ipairs(names) do
		local data = tree.ascendNameMap[name]
		local abg = data and data.ascendClass.background
		if abg then add(abg.image, abg.x, abg.y, abg.width, abg.height) end
	end
	return out
end

function commands.tree_layout()
	local spec = build.spec
	local tree = spec.tree
	local shown = shownAscendancies(spec)
	local nodes, connections, groups, usedGroups = {}, {}, {}, {}
	local minX, minY, maxX, maxY = math.huge, math.huge, -math.huge, -math.huge
	local ids = {}
	for id, node in pairs(spec.nodes) do
		if isShown(node, shown) then ids[#ids + 1] = id end
	end
	table.sort(ids)
	for _, id in ipairs(ids) do
		local node = spec.nodes[id]
		local lines = {}
		for i, line in ipairs(node.sd or {}) do lines[i] = tostring(line) end
		local sprites, size = nodeArt(tree, node)
		nodes[#nodes + 1] = { id = id, x = roundTo(node.x, 2), y = roundTo(node.y, 2),
			name = node.dn or tostring(id), type = treeType(node), icon = orNull(node.icon), stats = lines,
			group = node.g, orbit = node.o, orbit_index = node.oidx, ascendancy = orNull(node.ascendancyName),
			class_start = node.type == "ClassStart", sprites = sprites, size = size }
		usedGroups[node.g] = true
		local entry = nodes[#nodes]
		minX, minY = math.min(minX, entry.x), math.min(minY, entry.y)
		maxX, maxY = math.max(maxX, entry.x), math.max(maxY, entry.y)
	end
	-- Unlike PoB (which leaves class-start lines to its class background art),
	-- class-start connections are kept so the start node joins the tree.
	local seen = {}
	for _, id in ipairs(ids) do
		local a = spec.nodes[id]
		for _, connection in ipairs(a.connections or {}) do
			local b = spec.nodes[connection.id]
			local lo, hi = math.min(id, connection.id), math.max(id, connection.id)
			local key = lo .. ":" .. hi
			if b and b ~= a and not seen[key] and isShown(b, shown) and a.ascendancyName == b.ascendancyName then
				seen[key] = true
				connections[#connections + 1] = { a = id, b = connection.id, arc = connectorArc(tree, a, b, connection) }
			end
		end
	end
	local groupIds = {}
	for gid in pairs(usedGroups) do groupIds[#groupIds + 1] = gid end
	table.sort(groupIds)
	for _, gid in ipairs(groupIds) do
		local group = tree.groups[gid]
		local bg = group.background
		groups[#groups + 1] = { id = gid, x = roundTo(group.x * tree.scaleImage, 2),
			y = roundTo(group.y * tree.scaleImage, 2),
			background = bg and spriteKey(tree, bg.image) or json.null,
			background_half = (bg and bg.isHalfImage ~= nil) and true or false }
	end
	local radii = {}
	for i, r in ipairs(tree.orbitRadii) do radii[i] = r * tree.scaleImage end
	return { version = tostring(spec.treeVersion), orbit_radii = radii, nodes = nodes,
		connections = connections, groups = groups, class_art = classArt(spec),
		bounds = { min_x = minX, min_y = minY, max_x = maxX, max_y = maxY } }
end

function commands.tree_state()
	local spec = build.spec
	local allocated = {}
	local notables, keystones = {}, {}
	for id, node in pairs(spec.allocNodes) do
		allocated[#allocated + 1] = id
		if node.name and node.name ~= "" then
			if node.type == "Notable" then notables[#notables + 1] = node.name
			elseif node.type == "Keystone" then keystones[#keystones + 1] = node.name end
		end
	end
	table.sort(allocated)
	table.sort(notables)
	table.sort(keystones)
	local class = spec.tree.classes[spec.curClassId]
	local used = spec:CountAllocNodes()
	local granted = {}
	local env = build.calcsTab.mainEnv
	for gid in pairs((env and env.grantedPassives) or {}) do
		if not (spec.nodes[gid] and spec.nodes[gid].alloc) then granted[#granted + 1] = gid end
	end
	table.sort(granted)
	-- PoB2 only knows the level-100 maximum, not the points this character has.
	return { allocated = allocated, granted = granted, points_used = used, points_total = json.null,
		allocated_notables = notables, allocated_keystones = keystones,
		class_start = orNull(class and class.startNodeId), ascendancy = summary().ascendancy,
		tree_version = tostring(spec.treeVersion) }
end

-- Stats for clicking a node, through PoB's misc calculator as the tree
-- tooltip does; the build itself is not changed.
function commands.tree_eval(args)
	local id = tonumber(args.node_id)
	local spec = build.spec
	local node = id and spec.nodes[id]
	if not node then error("unknown passive node: " .. tostring(args.node_id), 0) end
	local result = { node_id = id, status = "unreachable", points = 0, path_ids = {}, path_names = {},
		depends_ids = {}, before = stats(), after = json.null, after_with_dependents = json.null }
	local env = build.calcsTab.mainEnv
	if node.alloc then
		result.status = "allocated"
		if node.type ~= "ClassStart" and node.type ~= "AscendClassStart" then
			local calcFunc = build.calcsTab:GetMiscCalculator()
			result.after = stats(calcFunc({ removeNodes = { [node] = true } }))
			-- As the tooltip does (PassiveTreeView AddNodeTooltip): node.depends holds the node
			-- and every allocated node that would be cut off with it.
			local depends = node.depends or {}
			local remove = {}
			for _, dep in ipairs(depends) do
				remove[dep] = true
				if dep ~= node then result.depends_ids[#result.depends_ids + 1] = dep.id end
			end
			table.sort(result.depends_ids)
			if #depends > 1 then result.after_with_dependents = stats(calcFunc({ removeNodes = remove })) end
		end
	elseif env and env.grantedPassives and env.grantedPassives[id] then
		-- Granted by an item: PoB removes it by id (the isGranted tooltip branch).
		result.status = "granted"
		result.after = stats(build.calcsTab:GetMiscCalculator()({ removeNodes = { [id] = true } }))
	elseif isShown(node, shownAscendancies(spec)) and node.path and node.path[1] then
		result.status = "add"
		result.points = #node.path
		result.path_ids, result.path_names = pathIds(node.path)
		local add = {}
		for _, step in ipairs(node.path) do add[step] = true end
		result.after = stats(build.calcsTab:GetMiscCalculator()({ addNodes = add }))
	end
	return result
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
