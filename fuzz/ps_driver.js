'use strict';
/**
 * Runs Pokemon Showdown battles in-process and frames the output the way
 * server/room-battle.ts would send it to each player over the websocket.
 *
 * Usage: node fuzz/ps_driver.js <path-to-pokemon-showdown-checkout>
 *
 * PS must be built (`node build` in the checkout) so that `dist/sim` exists.
 *
 * Talks JSON lines over stdin/stdout:
 *
 *   in:  {"cmd": "start", "format": "gen9randombattle", "seed": "gen5,...",
 *         "p1": {"name": "...", "seed": "gen5,...", "team": "<packed team>" or null}, "p2": {...},
 *         "roomid": "battle-..."}
 *        {"cmd": "validate", "format": "gen9ou", "team": "<packed team>"}
 *        {"cmd": "choose", "side": "p1", "choice": "move 1"}
 *        {"cmd": "inputlog"}
 *
 *   out: {"type": "state", "side": "p1", "rqid": 12, "state": {...}}  PS's true state, sent
 *         just before the frame of the request it belongs to. See `snapshot`
 *        {"type": "frame", "side": "p1", "data": ">battle-...\n|move|..."}
 *        {"type": "end", "winner": "...", "turns": 12, "inputLog": [...]}
 *        {"type": "inputlog", "inputLog": [...]}
 *        {"type": "validated", "problems": ["..."], "export": "<the team in PS's export format>"}
 *        {"type": "driver_error", "message": "...", "stack": "..."}
 */

const path = require('path');
const readline = require('readline');

// stdout is reserved for the JSON protocol: anything PS itself logs goes to stderr
console.log = console.error;
console.info = console.error;

const psDir = path.resolve(process.argv[2] || '../pokemon-showdown');
const sim = require(path.join(psDir, 'dist', 'sim'));
const { extractChannelMessages } = require(path.join(psDir, 'dist', 'sim', 'battle'));

const SIDES = ['p1', 'p2'];

let battle = null;
let roomid = '';
let rqid = 0;
// every time a pokemon was sent out disguised by Illusion, see `trackIllusions`
let disguises = [];

function emit(obj) {
	process.stdout.write(JSON.stringify(obj) + '\n');
}

function frame(side, lines) {
	if (!lines.length) return;
	emit({ type: 'frame', side, data: `>${roomid}\n${lines.join('\n')}` });
}

const toID = sim.toID || sim.Dex.toID;

/**
 * Remembers every switch-in that was disguised by Illusion.
 *
 * Unless the disguise was broken (`|replace|`) nobody watching the battle can know that what
 * happened to the pokemon on the field happened to zoroark and not to the pokemon it looked like.
 */
function trackIllusions() {
	const switchIn = battle.actions.switchIn;
	battle.actions.switchIn = function (pokemon, ...args) {
		closeDisguise(pokemon.side);
		const result = switchIn.call(this, pokemon, ...args);
		if (pokemon.illusion) {
			disguises.push({
				pokemon, as: pokemon.illusion, side: pokemon.side, logStart: battle.log.length, open: true, broken: false,
			});
		}
		return result;
	};
}

function updateDisguise(disguise) {
	const replaced = `|replace|${disguise.side.id}a`;
	disguise.broken ||= battle.log.slice(disguise.logStart).some(line => line.startsWith(replaced));
	disguise.logStart = battle.log.length;
}

function closeDisguise(side) {
	for (const disguise of disguises) {
		if (disguise.side !== side || !disguise.open) continue;
		updateDisguise(disguise);
		disguise.open = false;
	}
}

function effectStates(effects) {
	const out = {};
	for (const [id, state] of Object.entries(effects)) {
		out[id] = {};
		for (const key of ['duration', 'layers', 'counter', 'bestStat', 'hp', 'time']) {
			if (['number', 'string'].includes(typeof state[key])) out[id][key] = state[key];
		}
	}
	return out;
}

function pokemonSnapshot(pokemon, secretlyInvolved) {
	const species = pokemon.transformed ? pokemon.baseSpecies : pokemon.species;
	const base = battle.dex.species.get(species.baseSpecies);
	const speciesIds = [species.id];
	if (species.isCosmeticForme) speciesIds.push(toID(species.baseSpecies));
	return {
		name: pokemon.name,
		species: speciesIds,
		// every forme this pokemon could have, which identifies it within its team (species clause)
		formes: [base.name, ...(base.otherFormes || []), ...(base.cosmeticFormes || [])].map(toID),
		level: pokemon.level,
		hp: pokemon.hp,
		maxhp: pokemon.maxhp,
		status: pokemon.status,
		toxicStage: pokemon.status === 'tox' ? pokemon.statusState.stage : 0,
		item: pokemon.item,
		ability: pokemon.ability,
		abilityTriggered: battle.gen === 9 && !!(pokemon.swordBoost || pokemon.shieldBoost || pokemon.bondTriggered),
		types: pokemon.types.map(type => type.toLowerCase()),
		teraType: battle.gen === 9 ? toID(pokemon.teraType) : '',
		terastallized: toID(pokemon.terastallized),
		transformed: pokemon.transformed,
		stats: { ...(pokemon.transformed ? pokemon.storedStats : pokemon.baseStoredStats) },
		moves: pokemon.moveSlots.map(slot => ({
			id: slot.id === 'hiddenpower' ? `hiddenpower${toID(pokemon.hpType)}` : slot.id,
			pp: slot.pp,
		})),
		active: pokemon.isActive,
		disguised: !!pokemon.illusion,
		// involved in a disguise that was never revealed: a client cannot know its state
		unknowable: secretlyInvolved.has(pokemon),
	};
}

/** Everything `fuzz/state_check.py` compares foul-play's state to */
function snapshot() {
	const secretlyInvolved = new Set();
	for (const disguise of disguises) {
		if (disguise.open) updateDisguise(disguise);
		if (disguise.broken) continue;
		secretlyInvolved.add(disguise.pokemon);
		secretlyInvolved.add(disguise.as);
	}

	const sides = {};
	for (const side of battle.sides) {
		const active = side.active[0];
		const volatiles = active ? effectStates(active.volatiles) : {};
		// kept on the ability rather than as a volatile, but shown to the players like a volatile
		if (active?.ability === 'slowstart' && active.abilityState.counter) volatiles.slowstart = { counter: active.abilityState.counter };
		sides[side.id] = {
			pokemon: side.pokemon.map(p => pokemonSnapshot(p, secretlyInvolved)),
			boosts: active ? { ...active.boosts } : {},
			volatiles,
			// the position of the pokemon that the active pokemon looks like
			looksLike: active?.illusion ? side.pokemon.indexOf(active.illusion) : 0,
			sideConditions: effectStates(side.sideConditions),
			slotConditions: effectStates(side.slotConditions[0]),
		};
	}
	return {
		gen: battle.gen,
		turn: battle.turn,
		requestState: battle.requestState,
		weather: battle.field.weather,
		terrain: battle.field.terrain,
		pseudoWeather: effectStates(battle.field.pseudoWeather),
		sides,
	};
}

function send(type, data) {
	switch (type) {
	case 'update': {
		const channels = extractChannelMessages(data.join('\n'), [1, 2]);
		frame('p1', channels[1]);
		frame('p2', channels[2]);
		break;
	}
	case 'sideupdate': {
		const newline = data.indexOf('\n');
		const side = data.slice(0, newline);
		const line = data.slice(newline + 1);
		if (line.startsWith('|request|')) {
			// server/room-battle.ts adds the rqid before forwarding the request
			const request = JSON.parse(line.slice(9));
			request.rqid = ++rqid;
			emit({ type: 'state', side, rqid, state: snapshot() });
			frame(side, [`|request|${JSON.stringify(request)}`]);
		} else {
			frame(side, [line]);
		}
		break;
	}
	case 'end': {
		const log = JSON.parse(data);
		emit({ type: 'end', winner: log.winner, turns: log.turns, inputLog: log.inputLog });
		break;
	}
	default:
		emit({ type: 'driver_error', message: `unexpected battle output: ${type}`, stack: String(data) });
	}
}

/** What the server does with a team before a battle. The validator also corrects the team */
function validateTeam(format, packed) {
	const team = sim.Teams.unpack(packed);
	const problems = sim.TeamValidator.get(format).validateTeam(team) || [];
	return { team, problems };
}

function start(cmd) {
	roomid = cmd.roomid;
	rqid = 0;
	disguises = [];

	const teams = {};
	for (const side of SIDES) {
		if (!cmd[side].team) continue;
		const { team, problems } = validateTeam(cmd.format, cmd[side].team);
		if (problems.length) throw new Error(`${side}'s team is not legal: ${problems.join('; ')}`);
		teams[side] = team;
	}

	// the server sends these before any sim output
	const names = SIDES.map(s => cmd[s].name);
	for (const side of SIDES) {
		frame(side, ['|init|battle', `|title|${names.join(' vs. ')}`, ...names.map(n => `|j|☆${n}`)]);
	}

	battle = new sim.Battle({ formatid: cmd.format, seed: cmd.seed, send });
	trackIllusions();
	for (const side of SIDES) {
		battle.setPlayer(side, { name: cmd[side].name, seed: cmd[side].seed, team: teams[side] });
		battle.sendUpdates();
	}
}

function handle(cmd) {
	switch (cmd.cmd) {
	case 'start':
		start(cmd);
		break;
	case 'choose':
		battle.choose(cmd.side, cmd.choice);
		battle.sendUpdates();
		break;
	case 'validate': {
		const { team, problems } = validateTeam(cmd.format, cmd.team);
		emit({ type: 'validated', problems, export: sim.Teams.export(team) });
		break;
	}
	case 'inputlog':
		emit({ type: 'inputlog', inputLog: battle ? battle.inputLog : [] });
		break;
	default:
		throw new Error(`unknown command: ${cmd.cmd}`);
	}
}

const rl = readline.createInterface({ input: process.stdin });
rl.on('line', line => {
	if (!line.trim()) return;
	try {
		handle(JSON.parse(line));
	} catch (e) {
		emit({ type: 'driver_error', message: e.message, stack: e.stack });
	}
});
rl.on('close', () => process.exit(0));
