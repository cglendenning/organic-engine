using System.Collections;
using TreadShred.Progression;
using UnityEngine;
using UnityEngine.SceneManagement;

/// <summary>Picks random missions and loadouts; the game's own store-capture driver does the fighting.</summary>
public sealed class TreadShredBot : GameplayBot
{
    private const int TrailerMode = 17;
    private const int MissionsPerTier = 40;

    private int mission;
    private DifficultyTier tier;
    private PlayerMoverment player;

    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.SubsystemRegistration)]
    private static void SelectDriver()
    {
        if (!Requested)
            return;
        PlayerPrefs.DeleteAll();
        PlayerPrefs.SetInt("TreadShredStoreCaptureMode", TrailerMode);
    }

    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
    private static void Install()
    {
        if (Requested)
            Launch<TreadShredBot>();
    }

    protected override string Label => "Mission " + ((int)tier * MissionsPerTier + mission);

    protected override bool RunEnded => player == null || !AnyEnemyLeft();

    protected override IEnumerator BeginRun()
    {
        while (!SceneManager.GetActiveScene().name.StartsWith("Lv"))
            yield return null;

        mission = Dice.Next(1, MissionsPerTier + 1);
        tier = (DifficultyTier)Dice.Next(0, 3);
        var progress = TreadShredProgress.Ensure();
        progress.Progression.Replace(new ProgressionState
        {
            upgradeLevels = new[]
            {
                Dice.Next(0, ProgressionRules.LevelsPerTrack + 1),
                Dice.Next(0, ProgressionRules.LevelsPerTrack / 2 + 1),
                Dice.Next(0, ProgressionRules.LevelsPerTrack + 1)
            }
        });
        progress.SelectTier(tier);
        SceneManager.LoadScene("Lv" + mission, LoadSceneMode.Single);
        yield return new WaitForSeconds(1.3f);

        player = FindFirstObjectByType<PlayerMoverment>();
        if (player == null)
            yield break;
        var weapons = (PlayerMoverment.PlayerType[])System.Enum.GetValues(typeof(PlayerMoverment.PlayerType));
        player.typeplayer = weapons[Dice.Next(weapons.Length)];
        yield return new WaitForSeconds(0.4f + (float)Dice.NextDouble());
    }

    private static bool AnyEnemyLeft() =>
        FindObjectsByType<MoveEnemy>(FindObjectsInactive.Exclude, FindObjectsSortMode.None).Length > 0;
}
