using System.Collections;
using BikeJump.Core;
using BikeJump.Services;
using UnityEngine;

namespace BikeJump.Play
{
    /// <summary>
    /// Rides across Bike Jump's 5 3D worlds and 8 bikes using the game's stunt AI,
    /// pulling backflips, Nitro boosts, barrel smashes, and clean landings.
    /// </summary>
    [DefaultExecutionOrder(100)]
    public sealed class BikeJumpBot : GameplayBot
    {
        private const float Frame = 1f / 30f;
        private const int WarmupMinFrames = 75;
        private const int WarmupMaxFrames = 210;
        private const double MinTrackRemaining = 260.0;

        private GameRoot root;
        private AutoPlayer ai;
        private MotoDef moto;
        private Bike bike;

        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.BeforeSceneLoad)]
        private static void KeepRecordsApart()
        {
            if (!Requested)
                return;
            GameRoot.RecordsPrefix = "bot.";
            var records = new Records(GameRoot.RecordsPrefix);
            records.Forget();
            records.TutorialDone = true;
            records.AddCash(25000);
        }

        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
        private static void Install()
        {
            if (Requested)
                Launch<BikeJumpBot>();
        }

        protected override string Label => moto != null ? $"Moto {moto.Number}" : "Bike Jump";

        protected override bool RunEnded =>
            root == null || root.Now != GameRoot.State.Running || root.Run == null || root.Run.State != RunState.Running;

        protected override IEnumerator BeginRun()
        {
            while (root == null)
            {
                root = FindAnyObjectByType<GameRoot>();
                yield return null;
            }
            root.enabled = false;

            // Share all 8 bikes and all 5 worlds evenly across clips.
            bike = Catalog.Bikes[ClipIndex % Catalog.Bikes.Count];
            root.Records.AddCash(25000);
            root.Records.Choose(bike);

            var worldSlot = ClipIndex % Catalog.Worlds.Count;
            var tierOffset = Dice.Next(2) * 50;
            var motoNumber = tierOffset + worldSlot * MotoCatalog.MotosPerSeries + Dice.Next(1, MotoCatalog.MotosPerSeries + 1);
            moto = MotoCatalog.Get(motoNumber);

            root.BeginMoto(moto.Number, showStartScreen: false);
            ai = new AutoPlayer(root.Run);

            // Fast-forward past the opening straight so frame 1 is already mid-air stunt action.
            var warmup = Dice.Next(WarmupMinFrames, WarmupMaxFrames + 1);
            for (var i = 0; i < warmup && !RunEnded && root.Run.X < root.Run.FinishX - MinTrackRemaining; i++)
                root.Step(Frame, ai.Decide());
            yield return null;
        }

        private void Update()
        {
            if (root == null || ai == null || RunEnded)
                return;
            root.Step(Frame, ai.Decide());
        }
    }
}
