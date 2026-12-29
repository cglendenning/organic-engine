using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Reflection;
using SkySwirl;
using UnityEngine;

/// <summary>
/// Plans a path through the next gates and steers the ship along it. Gates turn, so a gap is judged by where it
/// will be when the ship arrives, not by where it is now.
/// </summary>
public sealed class SkySwirlBot : GameplayBot
{
    private const float OrbitRadius = 1.56f;
    private const float ShipRadius = 0.42f;
    private const float GateDepth = 1.2f;
    private const int GatesPlanned = 3;
    private const int Lanes = 72;
    private const float LaneStep = 360f / Lanes;
    private const int SafeMargin = 3;
    private const float MarginCost = 40f;
    private const float BlockedCost = 10000f;
    private const float OutOfReachCost = 50f;
    private const float FastestTurn = 230f;
    private const float FastestGateSpin = 200f;
    private const float LongestWarmUp = 8f;

    private static readonly PropertyInfo Angle = typeof(Player).GetProperty("OrbitAngleDegrees");
    private static readonly PropertyInfo Spin = typeof(Player).GetProperty("AngularVelocity");

    private readonly Dictionary<Brick, float> gateAngles = new Dictionary<Brick, float>();
    private float turnSpeed;

    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.SubsystemRegistration)]
    private static void ForgetSavedGame()
    {
        if (Requested)
            PlayerPrefs.DeleteAll();
    }

    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
    private static void Install()
    {
        if (Requested)
            Launch<SkySwirlBot>();
    }

    protected override string Label => CultureInfo.InvariantCulture.TextInfo.ToTitleCase(
        GameData.ThemeOfLevel(GameManager.Instance.SectorNumber).SectorName.ToLowerInvariant());

    protected override bool RunEnded =>
        GameManager.Instance.State != GameState.Playing && GameManager.Instance.State != GameState.SectorClear;

    protected override IEnumerator BeginRun()
    {
        while (GameManager.Instance == null)
            yield return null;
        yield return new WaitForSeconds(0.5f);
        GameData.SelectedCraftIndex = Dice.Next(GameData.Crafts.Length);
        GameData.TunnelProgress.Complete(Tunnels.Count);
        GameManager.Instance.TryStartTunnel(1 + Dice.Next(Tunnels.Count));
        var warmUp = 2f + (float)Dice.NextDouble() * LongestWarmUp;
        for (var until = Time.time + warmUp; Time.time < until && !RunEnded;)
            yield return null;
    }

    private void Update()
    {
        var game = GameManager.Instance;
        if (game == null || !game.IsPlaying())
            return;
        var current = game.player.OrbitAngleDegrees;
        var wanted = Mathf.Clamp(BestTurn(current, game.CurrentTunnelSpeed) * 8f, -FastestTurn, FastestTurn);
        turnSpeed = Mathf.Lerp(turnSpeed, wanted, Time.deltaTime * 12f);
        Angle.SetValue(game.player, Mathf.Repeat(current + turnSpeed * Time.deltaTime + 180f, 360f) - 180f);
        Spin.SetValue(game.player, turnSpeed);
    }

    /// <summary>Degrees to turn towards the cheapest path through the next gates. Lane 0 is where the ship is now.</summary>
    private float BestTurn(float current, float speed)
    {
        Physics.SyncTransforms();
        var gates = FindObjectsByType<Brick>(FindObjectsSortMode.None)
            .Where(gate => gate.transform.position.z > -GateDepth)
            .OrderBy(gate => gate.transform.position.z)
            .Select(gate => (gate, spin: SpinOf(gate), arrival: Mathf.Max(0f, gate.transform.position.z / speed)))
            .Take(GatesPlanned)
            .ToList();
        if (gates.Count == 0)
            return 0f;

        var costs = new float[Lanes];
        for (var i = gates.Count - 1; i > 0; i--)
        {
            var through = GateCosts(gates[i].gate, current - gates[i].spin * gates[i].arrival);
            var reach = FastestTurn * (gates[i].arrival - gates[i - 1].arrival);
            var following = costs;
            costs = Enumerable.Range(0, Lanes)
                .Select(from => Enumerable.Range(0, Lanes).Min(to => TurnCost(to - from, reach) + through[to] + following[to]))
                .ToArray();
        }
        var next = GateCosts(gates[0].gate, current - gates[0].spin * gates[0].arrival);
        var best = Enumerable.Range(0, Lanes)
            .OrderBy(to => TurnCost(to, FastestTurn * gates[0].arrival) + next[to] + costs[to])
            .First();
        return Mathf.DeltaAngle(0f, best * LaneStep);
    }

    private float SpinOf(Brick gate)
    {
        var angle = gate.transform.eulerAngles.z;
        var spin = gateAngles.TryGetValue(gate, out var before) ? Mathf.DeltaAngle(before, angle) / Time.deltaTime : 0f;
        gateAngles[gate] = angle;
        return Mathf.Abs(spin) > FastestGateSpin ? 0f : spin; // a reused gate jumps to a new angle
    }

    private static float TurnCost(int lanes, float reach)
    {
        var degrees = Mathf.Abs(Mathf.DeltaAngle(0f, lanes * LaneStep));
        return degrees + Mathf.Max(0f, degrees - reach) * OutOfReachCost;
    }

    /// <summary>What it costs to pass the gate in each lane, counted from the given angle.</summary>
    private static float[] GateCosts(Brick gate, float from)
    {
        var blocked = Enumerable.Range(0, Lanes).Select(lane => IsBlocked(gate, from + lane * LaneStep)).ToArray();
        return Enumerable.Range(0, Lanes).Select(lane =>
        {
            if (blocked[lane])
                return BlockedCost;
            var margin = 1;
            while (margin <= SafeMargin && !blocked[(lane + margin) % Lanes] && !blocked[(lane - margin + Lanes) % Lanes])
                margin++;
            return (SafeMargin + 1 - margin) * MarginCost;
        }).ToArray();
    }

    private static bool IsBlocked(Brick gate, float degrees)
    {
        var angle = degrees * Mathf.Deg2Rad;
        var at = new Vector3(Mathf.Sin(angle) * OrbitRadius, -Mathf.Cos(angle) * OrbitRadius, gate.transform.position.z);
        var depth = Vector3.forward * GateDepth;
        return Physics.OverlapCapsule(at - depth, at + depth, ShipRadius, ~0, QueryTriggerInteraction.Collide)
            .Any(hit => hit.CompareTag("Brick") && hit.GetComponentInParent<Brick>() == gate);
    }
}
