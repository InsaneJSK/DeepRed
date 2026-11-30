"""Wild-battle decisions with shared move facts, switching and HP medicine."""

from copy import deepcopy

from memory_state.battle_data import effectiveness

PROTOCOL = "wild-tactics-v1"
HEALING = {
    "POTION": 20,
    "SUPER POTION": 50,
    "HYPER POTION": 200,
    "MAX POTION": 9999,
    "FULL RESTORE": 9999,
}
PROMPT = """Win this Pokemon Red wild battle. Do not flee or capture the opponent.
Choose exactly one object from legal_actions as JSON, with no prose.
Prefer winning with fewer party members fainting, then conserve healing items,
then minimize decisions. Fight, switch and supported HP medicines are available;
mandatory dialogue advances automatically. A fainted active Pokemon requires a switch.
Both sides have Gen I types, move power/accuracy/effects and Special (not separate
SpA/SpD). Live battle stats already include stat-stage effects: do not apply them
twice. Reserve party stats are unmodified. Type multipliers describe damage, not
whether a status move works. The same reference information is available to all policies.
Use current HP, speed, types, available PP and previous outcomes to plan.
"""


def legal_actions(observation):
    allowed = observation["actions"]
    options = []
    if "fight" in allowed:
        options.extend(
            {"action": "fight", "move_index": m["index"]}
            for m in observation["battle"]["player"]["moves"]
            if m["pp"] > 0
        )
    if "switch" in allowed:
        options.extend(
            {"action": "switch", "party_index": i} for i in observation["battle"]["switch_options"]
        )
    if "use_item" in allowed:
        for item in observation["inventory"]:
            if item["name"] not in HEALING or item["quantity"] <= 0:
                continue
            for member in observation["party"]:
                if 0 < member["hp"] < member["max_hp"]:
                    options.append(
                        {
                            "action": "use_item",
                            "bag_index": item["index"],
                            "party_index": member["index"],
                        }
                    )
    if not options:
        raise ValueError("No supported tactical action")
    return options


def valid_action(action, options):
    return (
        isinstance(action, dict)
        and action in options
        and all(type(v) is int for k, v in action.items() if k != "action")
    )


def schema(options):
    return {
        "anyOf": [
            {
                "type": "object",
                "properties": {
                    key: {
                        "type": "string" if isinstance(value, str) else "integer",
                        "enum": [value],
                    }
                    for key, value in action.items()
                },
                "required": list(action),
                "additionalProperties": False,
            }
            for action in options
        ]
    }


def payload(observation, history):
    options = legal_actions(observation)
    party = deepcopy(observation["party"])
    enemy = observation["battle"]["opponent"]
    for member in party:
        for move in member["moves"]:
            move["type_multiplier"] = (
                effectiveness(move.get("type", "UNKNOWN_"), enemy["types"])
                if move.get("category") != "status"
                else None
            )
        member["incoming_type_multipliers"] = {
            move["type"]: effectiveness(move["type"], member["types"])
            for move in enemy["moves"]
            if "type" in move
        }
    return {
        "battle": observation["battle"],
        "party": party,
        "inventory": observation["inventory"],
        "healing_reference": HEALING,
        "legal_actions": options,
        "recent_outcomes": history,
    }


def estimated_damage(attacker, defender, move):
    """A transparent heuristic, not a complete Gen I battle simulator.

    Ignores critical hits, damage variance and special-effect damage formulas.
    Incoming/reserve type matching uses the same public bundle as observations.
    """
    if move.get("power", 0) <= 1 or move.get("category") == "status":
        return 0.0
    special = move["category"] == "special"
    attack = attacker["stats"]["special" if special else "attack"]
    defense = max(1, defender["stats"]["special" if special else "defense"])
    factor = effectiveness(move["type"], defender["types"])
    if factor is None:
        return 0.0
    stab = 1.5 if move["type"] in attacker["types"] else 1.0
    damage = (2 * attacker["level"] / 5 + 2) * move["power"] * attack / defense / 50 + 2
    return damage * stab * factor * move["accuracy_percent"] / 100 * 0.925


class TacticalPolicy:
    """Greedy damage with bounded, explicit healing and switch rules."""

    def choose(self, observation):
        battle, actions = observation["battle"], observation["legal_actions"]
        player, enemy = battle["player"], battle["opponent"]
        party = {p["index"]: p for p in observation["party"]}

        def attack_score(attacker, defender):
            return max(
                (estimated_damage(attacker, defender, m) for m in attacker["moves"] if m["pp"] > 0),
                default=0,
            )

        def survival_score(member):
            incoming = max(1, attack_score(enemy, member))
            return attack_score(member, enemy) * member["hp"] / incoming

        fights = [a for a in actions if a["action"] == "fight"]
        switches = [a for a in actions if a["action"] == "switch"]
        if not fights:
            if switches:
                return max(switches, key=lambda a: survival_score(party[a["party_index"]]))
            return actions[0]
        moves = {m["index"]: m for m in player["moves"]}
        best = max(fights, key=lambda a: estimated_damage(player, enemy, moves[a["move_index"]]))
        outgoing, incoming = attack_score(player, enemy), attack_score(enemy, player)
        if outgoing >= enemy["hp"] and player["stats"]["speed"] > enemy["stats"]["speed"]:
            return best
        heals = [
            a
            for a in actions
            if a["action"] == "use_item" and a["party_index"] == battle["active_party_index"]
        ]
        if heals and player["hp"] <= max(incoming, player["max_hp"] * 0.4):
            bag = {i["index"]: i for i in observation["inventory"]}
            return min(heals, key=lambda a: HEALING[bag[a["bag_index"]]["name"]])
        if switches:
            switch = max(switches, key=lambda a: survival_score(party[a["party_index"]]))
            reserve = party[switch["party_index"]]
            if reserve["hp"] > 2 * attack_score(enemy, reserve) and survival_score(
                reserve
            ) > 1.5 * survival_score(player):
                return switch
        return best
