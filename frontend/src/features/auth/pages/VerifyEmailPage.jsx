import { LoaderMark } from "@/shared/components/ui/global-loader";
import { useEffect, useRef, useState } from "react";
import { useDispatch, useSelector } from "react-redux";
import { Link, useParams } from "react-router-dom";
import { AlertCircle, ArrowRight, CheckCircle2, MailCheck } from "lucide-react";
import { Button } from "@/shared/components/ui/button";
import api from "@/shared/services/api";
import { fetchUserProfile } from "@/shared/store/authSlice";
import { getApiErrorMessage } from "@/shared/utils/apiErrors";
import AuthLayout from "../components/AuthLayout";

export default function VerifyEmailPage() {
  const { key } = useParams();
  const dispatch = useDispatch();
  const isAuthenticated = useSelector((state) => state.auth.isAuthenticated);
  const [status, setStatus] = useState("verifying");
  const [message, setMessage] = useState("");
  const submittedKeyRef = useRef("");

  useEffect(() => {
    if (!key) {
      setStatus("error");
      setMessage("Missing email verification key.");
      return;
    }
    if (submittedKeyRef.current === key) return;
    submittedKeyRef.current = key;

    api
      .post("users/auth/registration/verify-email/", { key })
      .then(() => {
        setStatus("verified");
        setMessage("Your email address has been verified.");
        if (isAuthenticated) {
          dispatch(fetchUserProfile());
        }
      })
      .catch((error) => {
        setStatus("error");
        setMessage(
          getApiErrorMessage(
            error,
            "Email verification failed. This link may have expired or already been used.",
          ),
        );
      });
  }, [key, isAuthenticated, dispatch]);

  return (
    <AuthLayout
      title={
        status === "verifying"
          ? "Verifying your email"
          : status === "verified"
            ? "Email verified"
            : "Verification failed"
      }
      description={
        status === "verifying"
          ? "Confirming your QuantNest account email address."
          : message
      }
      icon={MailCheck}
    >
      <div className="space-y-4">
        {status === "verifying" && (
          <div className="flex items-center justify-center gap-2 py-6 text-sm text-muted-foreground">
            <LoaderMark className="h-4 w-4" />
            <span>Verifying confirmation link…</span>
          </div>
        )}

        {status === "verified" && (
          <div className="flex items-start gap-2.5 rounded-xl border border-success/30 bg-success/10 p-3.5 text-sm text-success">
            <CheckCircle2 aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0" />
            <span>Your email is confirmed and your workspace is ready.</span>
          </div>
        )}

        {status === "error" && (
          <div
            role="alert"
            className="flex items-start gap-2.5 rounded-xl border border-destructive/30 bg-destructive/10 p-3.5 text-sm text-destructive-text"
          >
            <AlertCircle aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0" />
            <span>{message}</span>
          </div>
        )}

        {status !== "verifying" && (
          <Button asChild className="h-11 w-full rounded-full">
            <Link to={isAuthenticated ? "/overview" : "/login"}>
              {isAuthenticated ? "Continue to workspace" : "Continue to sign in"}
              <ArrowRight aria-hidden="true" className="h-4 w-4" />
            </Link>
          </Button>
        )}
      </div>
    </AuthLayout>
  );
}
