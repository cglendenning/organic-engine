using System.Collections;
using BallPlunge.Core;
using BallPlunge.Services;
using UnityEngine;

namespace BallPlunge.Play
{
    /// <summary>
    /// Plays the end of a level, from mid plunge to the confetti. Levels are the same every time, so each one is played
    /// unseen first to learn whether it is finished, how lively it is and when to start filming.
    /// </summary>
    [DefaultExecutionOrder(100)]
    public sealed class BallPlungeBot : GameplayBot
    {
        private const string Prefix = "bot.";
        private const float Frame = 1f / 30f;
        private const int UnseenFramesPerDrawnFrame = 60;
        private const int FirstLevel = 3;
        private const int LevelsTried = 30;
        private const int FewestSmashes = 2;
        private const float LongestLevel = 120f;
        private const float SecondsBeforeGoal = 10.2f;
        private const float SettleSeconds = 1f;
        private const float LooksAhead = 2f;
        // Fits the way from the ceiling down to the ball between the words at the top and at the bottom of a Short.
        private const float CameraLift = 0.76f;
        private const float FieldOfView = 25.7f;

        private GameRoot root;
        private AutoPlayer player;
        private int firstWorld;
        private int firstBall;

        protected override Vector2Int PictureSize => new Vector2Int(1080, 1920);

        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.BeforeSceneLoad)]
        private static void KeepRecordsApart()
        {
            if (!Requested)
                return;
            GameRoot.RecordsPrefix = Prefix;
            var records = new Records(Prefix);
            records.Forget();
            // The dancer follows the song, which plays in real time while the film does not. Without it he keeps the beat himself.
            records.Music = false;
        }

        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
        private static void Install()
        {
            if (Requested)
                Launch<BallPlungeBot>();
        }

        protected override string Label => "Level " + root.Run.Course.Level;

        protected override bool RunEnded => root.Run.EndedBy is End.Ceiling or End.Spikes;

        protected override IEnumerator BeginRun()
        {
            if (root == null)
            {
                var game = FindAnyObjectByType<GameRoot>();
                game.enabled = false;
                game.GetComponent<PictureQuality>().enabled = false;
                game.Camera.tag = "MainCamera";
                game.Camera.fieldOfView = FieldOfView;
                firstWorld = Dice.Next(Worlds.Count);
                firstBall = Dice.Next(Balls.All.Count);
                root = game;
            }
            player = null;
            Course course = null;
            var frames = 0;
            for (var tried = 0; frames == 0; tried++)
            {
                if (tried == LevelsTried)
                {
                    Fail("no lively level was finished in " + LevelsTried + " attempts");
                    yield break;
                }
                var world = (firstWorld + ClipIndex) % Worlds.Count;
                course = Course.ForLevel(Mathf.Max(FirstLevel, world * Worlds.Levels + 1 + Dice.Next(Worlds.Levels)));
                frames = FramesToGoal(course);
                yield return null;
            }

            FindAnyObjectByType<BallView>().Wear(Balls.All[(firstBall + ClipIndex) % Balls.All.Count]);
            root.Begin(course);
            root.Touch();
            var unseen = frames - (int)((SecondsBeforeGoal + SettleSeconds) / Frame);
            var unseenPlayer = new AutoPlayer(root.Run, LooksAhead);
            for (var i = 0; i < unseen; i++)
            {
                root.Step(Frame, unseenPlayer.Steer(Frame));
                if (i % UnseenFramesPerDrawnFrame == 0)
                    yield return null;
            }
            player = unseenPlayer;
            // The trail and the pieces of broken floors settle at the normal pace.
            for (var i = 0; i < SettleSeconds / Frame; i++)
                yield return null;
        }

        /// <summary>How many frames the player needs for a level, or 0 when it falls, or when the part to film is too quiet.</summary>
        private static int FramesToGoal(Course course)
        {
            var run = new Run(course);
            var rehearsal = new AutoPlayer(run, LooksAhead);
            var smashes = new System.Collections.Generic.List<int>();
            var frame = 0;
            run.Smashed += _ => smashes.Add(frame);
            while (run.EndedBy == End.None && frame * Frame < LongestLevel)
            {
                run.Advance(Frame, rehearsal.Steer(Frame));
                frame++;
            }
            var filmed = frame - (int)(SecondsBeforeGoal / Frame);
            return run.EndedBy == End.Goal && filmed > SettleSeconds / Frame && smashes.FindAll(at => at >= filmed).Count >= FewestSmashes ? frame : 0;
        }

        private void Update()
        {
            if (root == null || player == null || RunEnded)
                return;
            root.Step(Frame, root.Now == GameRoot.State.Running ? player.Steer(Frame) : 0);
            root.Camera.transform.position += Vector3.up * CameraLift;
        }
    }
}
