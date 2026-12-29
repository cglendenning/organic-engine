using System.Collections;
using System.Globalization;
using System.Reflection;
using SkySwirl;
using UnityEngine;

/// <summary>Looks down the tunnel for the clearest lane and steers the ship into it.</summary>
public sealed class SkySwirlBot : GameplayBot
{
    private const float OrbitRadius = 1.56f;
    private const float ShipRadius = 0.42f;
    private const float LookAhead = 45f;
    private const float LaneStep = 10f;
    private const float TurnCost = 0.05f;
    private const float FastestTurn = 230f;
    private const float LongestWarmUp = 8f;

    private static readonly PropertyInfo Angle = typeof(Player).GetProperty("OrbitAngleDegrees");
    private static readonly PropertyInfo Spin = typeof(Player).GetProperty("AngularVelocity");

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
        var best = current;
        var bestScore = float.MinValue;
        for (var turn = -180f; turn < 180f; turn += LaneStep)
        {
            var score = ClearDistance(current + turn) - Mathf.Abs(turn) * TurnCost;
            if (score <= bestScore)
                continue;
            bestScore = score;
            best = current + turn;
        }
        var wanted = Mathf.Clamp(Mathf.DeltaAngle(current, best) * 6f, -FastestTurn, FastestTurn);
        turnSpeed = Mathf.Lerp(turnSpeed, wanted, Time.deltaTime * 12f);
        Angle.SetValue(game.player, Mathf.Repeat(current + turnSpeed * Time.deltaTime + 180f, 360f) - 180f);
        Spin.SetValue(game.player, turnSpeed);
    }

    private static float ClearDistance(float degrees)
    {
        var angle = degrees * Mathf.Deg2Rad;
        var from = new Vector3(Mathf.Sin(angle) * OrbitRadius, -Mathf.Cos(angle) * OrbitRadius, -2f);
        var clear = LookAhead;
        foreach (var hit in Physics.SphereCastAll(from, ShipRadius, Vector3.forward, LookAhead, ~0, QueryTriggerInteraction.Collide))
            if (hit.collider.CompareTag("Brick"))
                clear = Mathf.Min(clear, hit.distance);
        return clear;
    }
}
