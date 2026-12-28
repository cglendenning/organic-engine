using System;
using System.Collections;
using CliffRoller.Core;
using CliffRoller.Services;
using UnityEngine;

namespace CliffRoller.Play
{
    /// <summary>Pushes the buildings into line as a quick player would, starting each clip somewhere new in a run.</summary>
    [DefaultExecutionOrder(100)]
    public sealed class CliffRollerBot : GameplayBot
    {
        private const float Frame = 1f / 30f;
        private const int UnseenFramesPerDrawnFrame = 300;
        private const int NearestStart = 20;
        private const int FurthestStart = 620;
        private const int UnseenBlocks = 6;
        private const float SafeSeconds = 0.8f;
        private const float DaringSeconds = 0.3f;
        private const float SwipeSeconds = 0.13f;
        private const float BowSeconds = 2.4f;
        private const float ViewHeight = 15f;

        private GameRoot root;
        private float swipeWait;
        private float bow;
        private float nerve;

        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.BeforeSceneLoad)]
        private static void KeepRecordsApart()
        {
            if (!Requested)
                return;
            GameRoot.RecordsPrefix = "bot.";
            // The first lesson holds the cube still until the player swipes.
            new Records(GameRoot.RecordsPrefix).Learned = true;
        }

        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
        private static void Install()
        {
            if (Requested)
                Launch<CliffRollerBot>();
        }

        protected override string Label => Acts.Name(root.Run.Act);

        protected override bool RunEnded => root.Now != GameRoot.State.Running && root.Now != GameRoot.State.ActEnd;

        protected override IEnumerator BeginRun()
        {
            if (root == null)
            {
                root = FindAnyObjectByType<GameRoot>();
                root.enabled = false;
                root.GetComponent<PictureQuality>().enabled = false;
                root.Camera.tag = "MainCamera";
            }
            root.StartRun(Dice.Next());
            var start = Dice.Next(NearestStart, FurthestStart);
            while (!RunEnded && root.Run.Distance < start - UnseenBlocks)
            {
                for (var i = 0; i < UnseenFramesPerDrawnFrame && !RunEnded && root.Run.Distance < start - UnseenBlocks; i++)
                    Play();
                yield return null;
            }
            // Rain, sparks and the city settle while the last blocks are rolled at the normal pace.
            while (!RunEnded && (root.Run.Distance < start || root.Now != GameRoot.State.Running))
                yield return null;
        }

        private void Update()
        {
            if (root == null || RunEnded)
                return;
            Play();
            root.Camera.fieldOfView = 2f * Mathf.Atan(ViewHeight / 2f / 60f) * Mathf.Rad2Deg;
        }

        private void Play()
        {
            root.Step(Frame, Swipe());
            bow = root.Now == GameRoot.State.ActEnd ? bow + Frame : 0f;
            if (bow >= BowSeconds)
                root.StartNextAct();
        }

        /// <summary>One swipe at a time, sometimes at the last moment.</summary>
        private int Swipe()
        {
            swipeWait -= Frame;
            var target = root.Run.Target;
            if (root.Now != GameRoot.State.Running || target == null || swipeWait > 0f)
                return 0;
            var seconds = (target.Index - 0.5 - root.Run.Distance) / Pace.Speed(root.Run.Distance);
            var swipesLeft = Math.Abs(target.Shift) - 1;
            if (seconds > Mathf.Lerp(DaringSeconds, SafeSeconds, nerve) + swipesLeft * SwipeSeconds)
                return 0;
            swipeWait = SwipeSeconds;
            nerve = (float)Dice.NextDouble();
            return -Math.Sign(target.Shift);
        }
    }
}
